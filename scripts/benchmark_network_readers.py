#!/usr/bin/env python3
"""Benchmark GHSCI's canonical PBF→OSMnx path against a parity oracle.

The benchmark deliberately runs each method in a fresh subprocess so peak RSS
and wall time are comparable. Supply the same complete, timestamp-pinned PBF to
both methods; the Las Palmas study region is the default AOI:

* ``pbf_osmnx_xml``: the production semantics. It selects the published GHSCI
  pedestrian ways from the PBF, writes reference-complete OSM XML, lets OSMnx
  construct the raw graph, then mirrors ``graph_from_polygon``'s buffered
  truncate -> simplify -> final truncate -> street-count sequence.
* ``pbf_osmnx_json``: a test-only oracle. The same selected PBF elements are
  represented as an Overpass-style response and passed to OSMnx's response
  parser. It is intentionally not a production backend.

This is an engineering benchmark, not a unit test: its JSON output is intended
for reviewed performance/parity evidence and is not a stable golden fixture.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
import tempfile
import time
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from typing import Any

import networkx as nx
import osmium
import psutil

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGION = ROOT / "src/ghsci/loaders/data/las_palmas_urban_study_region.geojson"
DEFAULT_TARGET_CRS = "EPSG:5635"
METHODS = ("pbf_osmnx_xml", "pbf_osmnx_json")


def _region(path: Path, *, buffer_m: float, target_crs: str) -> Any:
    import geopandas as gpd
    from shapely.geometry import shape

    from ghsci.roi._geometry import buffer_polygon

    payload = json.loads(path.read_text())
    if isinstance(payload, list):
        if not payload or "geojson" not in payload[0]:
            raise ValueError(f"Nominatim response {path} has no polygon result")
        geom = shape(payload[0]["geojson"])
    else:
        geom = gpd.read_file(path).to_crs("EPSG:4326").geometry.union_all()
    return buffer_polygon(geom, buffer_m, crs=target_crs)


class _XmlJsonCollector(osmium.SimpleHandler):
    """Represent the production XML as an Overpass-style response."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[dict[str, Any]] = []

    def node(self, node: Any) -> None:
        element: dict[str, Any] = {
            "type": "node",
            "id": node.id,
            "lat": node.location.lat,
            "lon": node.location.lon,
        }
        tags = dict(node.tags)
        if tags:
            element["tags"] = tags
        self.elements.append(element)

    def way(self, way: Any) -> None:
        element: dict[str, Any] = {
            "type": "way",
            "id": way.id,
            "nodes": [node.ref for node in way.nodes],
        }
        tags = dict(way.tags)
        if tags:
            element["tags"] = tags
        self.elements.append(element)


def _finish_osmnx_graph(raw_graph: Any, *, region: Any, target_crs: str) -> Any:
    """Apply graph_from_polygon's spatial processing to a raw OSMnx graph."""

    import osmnx as ox

    region_proj, region_crs = ox.projection.project_geometry(region)
    buffered_proj = region_proj.buffer(500)
    region_buffered, _ = ox.projection.project_geometry(
        buffered_proj, crs=region_crs, to_latlong=True
    )

    graph_buffered = ox.truncate.truncate_graph_polygon(
        raw_graph, region_buffered, truncate_by_edge=False
    )
    graph_buffered = ox.truncate.largest_component(graph_buffered, strongly=False)
    graph_buffered = ox.simplification.simplify_graph(graph_buffered)

    graph = ox.truncate.truncate_graph_polygon(
        graph_buffered, region, truncate_by_edge=False
    )
    graph = ox.truncate.largest_component(graph, strongly=False)
    street_count = ox.stats.count_streets_per_node(graph_buffered, nodes=graph.nodes)
    nx.set_node_attributes(graph, street_count, name="street_count")
    return ox.projection.project_graph(graph, to_crs=target_crs)


def _build_pbf_osmnx_xml(
    *, pbf: Path, region: Any, target_crs: str, work_dir: Path
) -> tuple[Any, dict[str, Any]]:
    """Build from local PBF while preserving OSMnx graph construction/order."""

    from ghsci.loaders.builtins.network import _build_osmnx_graph, _guard_polygon
    from ghsci.loaders.builtins.network_profiles import resolve_profile
    from ghsci.loaders.builtins.osm_network_extract import extract_network_xml

    xml_path, manifest = extract_network_xml(
        source_pbf=pbf,
        required_bounds=tuple(float(value) for value in _guard_polygon(region).bounds),
        profile=resolve_profile("ghsci_pedestrian"),
        work_dir=work_dir,
    )

    graph = _build_osmnx_graph(
        xml_path=xml_path,
        region_polygon=region,
        profile=resolve_profile("ghsci_pedestrian"),
        simplify=True,
        retain_all=False,
        connection_threshold=None,
        target_crs=target_crs,
    )
    return graph, manifest.to_dict()


def _build_existing_osmnx_xml(
    *, xml_path: Path, region: Any, target_crs: str
) -> tuple[Any, dict[str, Any]]:
    """Build the oracle from a frozen, reference-complete production XML."""

    from ghsci.loaders.builtins.network import _build_osmnx_graph
    from ghsci.loaders.builtins.network_profiles import resolve_profile

    graph = _build_osmnx_graph(
        xml_path=xml_path,
        region_polygon=region,
        profile=resolve_profile("ghsci_pedestrian"),
        simplify=True,
        retain_all=False,
        connection_threshold=None,
        target_crs=target_crs,
    )
    return graph, {
        "source_xml": str(xml_path),
        "source_xml_bytes": xml_path.stat().st_size,
    }


def _build_pbf_osmnx_json(
    *, pbf: Path, region: Any, target_crs: str, work_dir: Path
) -> tuple[Any, dict[str, Any]]:
    """Build the identical PBF elements through OSMnx's Overpass JSON path."""

    from osmnx.graph import _create_graph

    from ghsci.loaders.builtins.network import (
        _guard_polygon,
        _osmnx_profile_settings,
    )
    from ghsci.loaders.builtins.network_profiles import resolve_profile
    from ghsci.loaders.builtins.osm_network_extract import extract_network_xml

    profile = resolve_profile("ghsci_pedestrian")
    xml_path, manifest = extract_network_xml(
        source_pbf=pbf,
        required_bounds=tuple(float(value) for value in _guard_polygon(region).bounds),
        profile=profile,
        work_dir=work_dir,
    )
    collector = _XmlJsonCollector()
    collector.apply_file(str(xml_path), locations=False)
    with _osmnx_profile_settings(profile):
        raw_graph = _create_graph(
            [{"elements": collector.elements}], bidirectional=profile.bidirectional
        )
    graph = _finish_osmnx_graph(raw_graph, region=region, target_crs=target_crs)
    return graph, manifest.to_dict()


def _normalized_osmids(value: Any) -> tuple[str, ...]:
    if isinstance(value, (list, tuple, set)):
        return tuple(sorted(str(v) for v in value))
    return (str(value),)


def _edge_signatures(graph: Any) -> list[str]:
    signatures: list[str] = []
    for u, v, data in graph.edges(data=True):
        osmids = ",".join(_normalized_osmids(data.get("osmid")))
        signatures.append(f"{u}|{v}|{osmids}")
    return sorted(signatures)


def _keyed_edge_signatures(graph: Any) -> list[str]:
    signatures: list[str] = []
    for u, v, key, data in graph.edges(keys=True, data=True):
        osmids = ",".join(_normalized_osmids(data.get("osmid")))
        signatures.append(f"{u}|{v}|{key}|{osmids}")
    return sorted(signatures)


def _endpoint_signatures(graph: Any, *, directed: bool) -> list[str]:
    signatures: list[str] = []
    for u, v in graph.edges():
        endpoints = (str(u), str(v))
        if not directed:
            endpoints = tuple(sorted(endpoints))
        signatures.append("|".join(endpoints))
    return sorted(signatures)


def _canonical_value(value: Any) -> Any:
    """Convert graph attributes to deterministic, JSON-hashable values."""

    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, dict):
        return {
            str(key): _canonical_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        # OSMnx aggregates attributes such as ``osmid`` and ``name`` from sets
        # during simplification, so their list order is not graph semantics.
        return sorted((_canonical_value(item) for item in value), key=repr)
    if isinstance(value, set):
        return sorted((_canonical_value(item) for item in value), key=repr)
    if hasattr(value, "wkb_hex"):
        return {"wkb_hex": value.wkb_hex}
    if hasattr(value, "item"):
        return _canonical_value(value.item())
    return str(value)


def _canonical_graph_sha256(graph: Any) -> str:
    graph_attributes = {
        key: value for key, value in graph.graph.items() if key != "created_date"
    }
    payload = {
        "graph": _canonical_value(graph_attributes),
        "nodes": [
            [str(node), _canonical_value(data)]
            for node, data in sorted(
                graph.nodes(data=True), key=lambda row: str(row[0])
            )
        ],
        "edges": [
            [str(u), str(v), str(key), _canonical_value(data)]
            for u, v, key, data in sorted(
                graph.edges(keys=True, data=True),
                key=lambda row: (str(row[0]), str(row[1]), str(row[2])),
            )
        ],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _summary(graph: Any, *, method: str, details: dict[str, Any]) -> dict[str, Any]:
    component_sizes = sorted(
        (len(c) for c in nx.weakly_connected_components(graph)), reverse=True
    )
    street_counts = {
        str(node): int(data["street_count"])
        for node, data in graph.nodes(data=True)
        if data.get("street_count") is not None
    }
    return {
        "method": method,
        "nodes": len(graph),
        "edges": graph.number_of_edges(),
        "node_ids": sorted(str(node) for node in graph.nodes),
        "edge_signatures": _edge_signatures(graph),
        "keyed_edge_signatures": _keyed_edge_signatures(graph),
        "directed_endpoint_signatures": _endpoint_signatures(graph, directed=True),
        "undirected_endpoint_signatures": _endpoint_signatures(graph, directed=False),
        "total_edge_length_m": sum(
            float(data.get("length") or 0.0) for _, _, data in graph.edges(data=True)
        ),
        "canonical_content_sha256": _canonical_graph_sha256(graph),
        "component_sizes": component_sizes,
        "street_counts": street_counts,
        "details": details,
    }


def _worker(args: argparse.Namespace) -> int:
    region = _region(
        args.region, buffer_m=args.region_buffer_m, target_crs=args.target_crs
    )
    method = args.method
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="ghsci-network-parity-") as tmp:
        if method == "pbf_osmnx_xml":
            if args.source_xml is None:
                graph, details = _build_pbf_osmnx_xml(
                    pbf=args.pbf,
                    region=region,
                    target_crs=args.target_crs,
                    work_dir=Path(tmp),
                )
            else:
                graph, details = _build_existing_osmnx_xml(
                    xml_path=args.source_xml,
                    region=region,
                    target_crs=args.target_crs,
                )
        elif method == "pbf_osmnx_json":
            graph, details = _build_pbf_osmnx_json(
                pbf=args.pbf,
                region=region,
                target_crs=args.target_crs,
                work_dir=Path(tmp),
            )
        else:  # Defensive guard for direct calls that bypass argparse.
            raise ValueError(f"Unsupported benchmark method: {method!r}")
    result = _summary(graph, method=method, details=details)
    result["worker_wall_seconds"] = time.perf_counter() - started
    args.output.write_text(json.dumps(result, separators=(",", ":")))
    return 0


def _run_method(args: argparse.Namespace, method: str, output: Path) -> dict[str, Any]:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--method",
        method,
        "--pbf",
        str(args.pbf),
        "--region",
        str(args.region),
        "--region-buffer-m",
        str(args.region_buffer_m),
        "--target-crs",
        args.target_crs,
        "--output",
        str(output),
    ]
    if args.source_xml is not None:
        command.extend(["--source-xml", str(args.source_xml)])
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    started = time.perf_counter()
    process = subprocess.Popen(command, env=env)
    monitored = psutil.Process(process.pid)
    peak_rss = 0
    while process.poll() is None:
        try:
            rss = monitored.memory_info().rss
            peak_rss = max(peak_rss, rss)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
        time.sleep(0.02)
    wall = time.perf_counter() - started
    if process.returncode != 0:
        raise RuntimeError(
            f"{method} worker failed with exit code {process.returncode}"
        )
    result = json.loads(output.read_text())
    result["wall_seconds"] = wall
    result["peak_rss_bytes"] = peak_rss
    result["peak_rss_mib"] = peak_rss / (1024 * 1024)
    return result


def _pairwise(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    nodes_a = set(a["node_ids"])
    nodes_b = set(b["node_ids"])
    edges_a = Counter(a["edge_signatures"])
    edges_b = Counter(b["edge_signatures"])
    keyed_edges_a = Counter(a["keyed_edge_signatures"])
    keyed_edges_b = Counter(b["keyed_edge_signatures"])
    directed_a = Counter(a["directed_endpoint_signatures"])
    directed_b = Counter(b["directed_endpoint_signatures"])
    undirected_a = Counter(a["undirected_endpoint_signatures"])
    undirected_b = Counter(b["undirected_endpoint_signatures"])
    shared_edges = sum((edges_a & edges_b).values())
    total_edges = sum((edges_a | edges_b).values())
    shared_directed = sum((directed_a & directed_b).values())
    total_directed = sum((directed_a | directed_b).values())
    shared_undirected = sum((undirected_a & undirected_b).values())
    total_undirected = sum((undirected_a | undirected_b).values())
    comparable_street_nodes = {
        node
        for node in nodes_a & nodes_b
        if node in a["street_counts"] and node in b["street_counts"]
    }
    shared_street_counts = sum(
        1
        for node in comparable_street_nodes
        if a["street_counts"].get(node) == b["street_counts"].get(node)
    )
    return {
        "a": a["method"],
        "b": b["method"],
        "exact_node_set": nodes_a == nodes_b,
        "exact_edge_multiset": edges_a == edges_b,
        "exact_keyed_edge_multiset": keyed_edges_a == keyed_edges_b,
        "exact_directed_topology": directed_a == directed_b,
        "exact_undirected_topology": undirected_a == undirected_b,
        "exact_canonical_graph_content": (
            a["canonical_content_sha256"] == b["canonical_content_sha256"]
        ),
        "shared_nodes": len(nodes_a & nodes_b),
        "nodes_only_a": len(nodes_a - nodes_b),
        "nodes_only_b": len(nodes_b - nodes_a),
        "node_jaccard": len(nodes_a & nodes_b) / len(nodes_a | nodes_b),
        "shared_edges": shared_edges,
        "edges_only_a": sum((edges_a - edges_b).values()),
        "edges_only_b": sum((edges_b - edges_a).values()),
        "edge_jaccard": shared_edges / total_edges if total_edges else 1.0,
        "shared_directed_endpoints": shared_directed,
        "directed_endpoint_jaccard": (
            shared_directed / total_directed if total_directed else 1.0
        ),
        "shared_undirected_endpoints": shared_undirected,
        "undirected_endpoint_jaccard": (
            shared_undirected / total_undirected if total_undirected else 1.0
        ),
        "street_count_nodes_comparable": len(comparable_street_nodes),
        "shared_node_street_count_matches": shared_street_counts,
        "shared_node_street_count_match_rate": (
            shared_street_counts / len(comparable_street_nodes)
            if comparable_street_nodes
            else None
        ),
        "edge_length_delta_pct": (
            (b["total_edge_length_m"] - a["total_edge_length_m"])
            / a["total_edge_length_m"]
            * 100
        ),
    }


def _orchestrate(args: argparse.Namespace) -> int:
    args.results_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for method in args.methods:
        output = args.results_dir / f"{method}.json"
        print(f"Running {method}...", flush=True)
        result = _run_method(args, method, output)
        results.append(result)
        print(
            f"  {result['nodes']:,} nodes, {result['edges']:,} edges, "
            f"{result['wall_seconds']:.2f}s, {result['peak_rss_mib']:.1f} MiB",
            flush=True,
        )

    comparisons = [
        _pairwise(results[i], results[j])
        for i in range(len(results))
        for j in range(i + 1, len(results))
    ]
    report = {
        "runtime": {
            "python": platform.python_version(),
            "osmnx": version("osmnx"),
            "networkx": version("networkx"),
            "osmium": version("osmium"),
        },
        "fixture": {
            "pbf": str(args.pbf),
            "pbf_bytes": args.pbf.stat().st_size,
            "region": str(args.region),
            "region_buffer_m": args.region_buffer_m,
            "target_crs": args.target_crs,
        },
        "results": [
            {
                k: v
                for k, v in result.items()
                if k
                not in {
                    "node_ids",
                    "edge_signatures",
                    "keyed_edge_signatures",
                    "directed_endpoint_signatures",
                    "undirected_endpoint_signatures",
                    "street_counts",
                }
            }
            for result in results
        ],
        "comparisons": comparisons,
    }
    report_path = args.results_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print(f"Report: {report_path}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--method", choices=METHODS)
    parser.add_argument("--methods", nargs="+", choices=METHODS, default=list(METHODS))
    parser.add_argument(
        "--pbf",
        type=Path,
        required=True,
        help="Complete, timestamp-pinned OSM PBF covering the AOI plus 500 m guard.",
    )
    parser.add_argument(
        "--source-xml",
        type=Path,
        help=(
            "Frozen reference-complete production XML to use as the XML oracle; "
            "skips PBF extraction without weakening the PBF coverage preflight."
        ),
    )
    parser.add_argument("--region", type=Path, default=DEFAULT_REGION)
    parser.add_argument("--region-buffer-m", type=float, default=0.0)
    parser.add_argument("--target-crs", default=DEFAULT_TARGET_CRS)
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=ROOT / "reports/network-reader-benchmark",
    )
    parser.add_argument("--output", type=Path)
    return parser


def main() -> int:
    args = _parser().parse_args()
    if args.worker:
        if args.method is None or args.output is None:
            raise SystemExit("--worker requires --method and --output")
        return _worker(args)
    return _orchestrate(args)


if __name__ == "__main__":
    raise SystemExit(main())
