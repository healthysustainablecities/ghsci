#!/usr/bin/env python3
"""Fresh-process Rome gate for the production columnar network core.

This remains an engineering benchmark: it invokes production modules directly
but does not select or mutate the production loader backend.
"""

from __future__ import annotations

import argparse
import json
import platform
import resource
import shutil
import tempfile
import time
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import Any

from shapely.geometry import shape

from ghsci.loaders.builtins.network import _guard_polygon
from ghsci.loaders.builtins.network_profiles import resolve_profile
from ghsci.spatial.columnar_network import (
    ColumnarNetworkOptions,
    build_columnar_network,
    semantic_network_tables_sha256,
)
from ghsci.spatial.network_io import write_network_tables_parquet
from ghsci.storage.duckdb.osm_network import DuckDbOsmPbfNetworkReader
from ghsci.storage.interfaces.osm_network import (
    OsmNetworkReadSpec,
    OsmTagExclusion,
)

ROME_ORACLE_COUNTS = {
    "guarded_raw": {"nodes": 841548, "edges": 1819952},
    "guarded_component": {"nodes": 810453, "edges": 1759684},
    "guarded_simplified": {"nodes": 164796, "edges": 468370},
    "final_truncated": {"nodes": 158630, "edges": 452660},
    "final_component": {"nodes": 158435, "edges": 452352},
}


def _region(path: Path) -> Any:
    payload = json.loads(path.read_text())
    if isinstance(payload, list):
        if not payload or "geojson" not in payload[0]:
            raise ValueError(f"Nominatim response {path} has no polygon result")
        return shape(payload[0]["geojson"])
    if payload.get("type") == "FeatureCollection":
        import shapely

        return shapely.union_all(
            [shape(feature["geometry"]) for feature in payload["features"]]
        )
    if payload.get("type") == "Feature":
        return shape(payload["geometry"])
    return shape(payload)


def _max_rss_mib() -> float:
    rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return rss / (1024 * 1024) if platform.system() == "Darwin" else rss / 1024


def _run(args: argparse.Namespace) -> dict[str, Any]:
    profile = resolve_profile(args.profile)
    region = _region(args.region)
    reader = DuckDbOsmPbfNetworkReader(
        memory_limit_mib=args.duckdb_memory_mib,
        temp_parent=args.temp_parent,
    )
    spec = OsmNetworkReadSpec(
        required_tags=profile.required_tags,
        exclusions=tuple(
            OsmTagExclusion(key=rule.key, pattern=rule.pattern)
            for rule in profile.exclusions
        ),
        bidirectional=profile.bidirectional,
    )
    started = time.perf_counter()
    result = build_columnar_network(
        reader=reader,
        pbf_path=args.pbf,
        region_polygon=region,
        guarded_polygon=_guard_polygon(region),
        read_spec=spec,
        target_crs=args.target_crs,
        options=ColumnarNetworkOptions(simplify=True, retain_all=False),
    )
    with tempfile.TemporaryDirectory(prefix="ghsci-columnar-network-") as temp:
        root = Path(temp)
        nodes_path = root / "nodes.parquet"
        edges_path = root / "edges.parquet"
        write_network_tables_parquet(result.nodes, result.edges, nodes_path, edges_path)
        artifact_bytes = nodes_path.stat().st_size + edges_path.stat().st_size
        if args.keep_artifacts is not None:
            args.keep_artifacts.mkdir(parents=True, exist_ok=True)
            shutil.copy2(nodes_path, args.keep_artifacts / nodes_path.name)
            shutil.copy2(edges_path, args.keep_artifacts / edges_path.name)

    wall_seconds = time.perf_counter() - started
    max_rss_mib = _max_rss_mib()
    counts = {name: asdict(count) for name, count in result.stage_counts.items()}
    exact_stage_counts = counts == ROME_ORACLE_COUNTS
    return {
        "method": "production_columnar_network_core",
        "read_stats": asdict(result.read_stats),
        "stage_counts": counts,
        "oracle_counts": ROME_ORACLE_COUNTS,
        "exact_stage_counts": exact_stage_counts,
        "semantic_network_sha256": semantic_network_tables_sha256(
            result.nodes, result.edges
        ),
        "stage_seconds": dict(sorted(result.stage_seconds.items())),
        "spill_bytes": result.read_stats.spill_bytes,
        "core_peak_rss_bytes": result.peak_rss_bytes,
        "artifact_bytes": artifact_bytes,
        "wall_seconds": wall_seconds,
        "max_rss_mib": max_rss_mib,
        "gate_pass": (
            exact_stage_counts
            and wall_seconds <= args.max_wall_seconds
            and max_rss_mib <= args.max_rss_mib
        ),
        "limits": {
            "max_wall_seconds": args.max_wall_seconds,
            "max_rss_mib": args.max_rss_mib,
        },
        "runtime": {
            "python": platform.python_version(),
            "duckdb": version("duckdb"),
            "pyrosm": version("pyrosm"),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pbf", type=Path, required=True)
    parser.add_argument("--region", type=Path, required=True)
    parser.add_argument("--target-crs", required=True)
    parser.add_argument("--profile", default="ghsci_pedestrian")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--keep-artifacts", type=Path)
    parser.add_argument("--temp-parent", type=Path)
    parser.add_argument("--duckdb-memory-mib", type=int, default=768)
    parser.add_argument("--max-wall-seconds", type=float, default=55.0)
    parser.add_argument("--max-rss-mib", type=float, default=3072.0)
    args = parser.parse_args()
    result = _run(args)
    rendered = json.dumps(result, indent=2)
    if args.output is not None:
        args.output.write_text(rendered)
    print(rendered)
    return 0 if result["gate_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
