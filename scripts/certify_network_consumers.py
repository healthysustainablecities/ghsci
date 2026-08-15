#!/usr/bin/env python3
"""Certify graph-adapter versus table-native network consumers.

Runs each representation in a fresh subprocess, hashes the routing graph,
node coordinates, edge spatial index, and consolidated intersections, then
reports wall time and memory. The command exits non-zero on semantic drift.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import resource
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import psutil


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--nodes", type=Path, required=True)
    parser.add_argument("--edges", type=Path, required=True)
    parser.add_argument("--target-crs", required=True)
    parser.add_argument("--artifact-sha", default="certification")
    parser.add_argument("--intersection-tolerance-m", type=float, default=12.0)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--mode", choices=("graph", "tables"), help=argparse.SUPPRESS)
    return parser


def _update(digest: Any, *parts: Any) -> None:
    digest.update("\x1f".join(map(str, parts)).encode())
    digest.update(b"\n")


def _semantic_digests(
    rx_graph: Any, kdtree: Any, edge_index: Any, intersections: Any
) -> dict[str, str]:
    osm_id = {idx: str(rx_graph[idx]["osmnx_id"]) for idx in rx_graph.node_indices()}
    routing = hashlib.sha256()
    routing_records = []
    for u, v, weight in rx_graph.weighted_edge_list():
        endpoints = sorted((osm_id[u], osm_id[v]))
        routing_records.append((*endpoints, float(weight).hex()))
    for record in sorted(routing_records):
        _update(routing, *record)

    nodes = hashlib.sha256()
    node_records = []
    for idx, (x, y) in enumerate(kdtree.data):
        node_records.append((osm_id[idx], float(x).hex(), float(y).hex()))
    for record in sorted(node_records):
        _update(nodes, *record)

    edges = hashlib.sha256()
    edge_records = []
    for endpoints, length, geom in zip(
        edge_index.endpoints,
        edge_index.lengths,
        edge_index.geoms,
        strict=True,
    ):
        edge_records.append(
            (
                osm_id[endpoints[0]],
                osm_id[endpoints[1]],
                float(length).hex(),
                geom.wkb_hex,
            )
        )
    for record in sorted(edge_records):
        _update(edges, *record)

    points = hashlib.sha256()
    for x, y in sorted(map(tuple, intersections)):
        _update(points, float(x).hex(), float(y).hex())
    return {
        "routing_sha256": routing.hexdigest(),
        "node_coordinates_sha256": nodes.hexdigest(),
        "edge_index_sha256": edges.hexdigest(),
        "intersections_sha256": points.hexdigest(),
    }


def _max_rss_mib() -> float:
    value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    # macOS reports bytes; Linux reports KiB.
    divisor = 1024**2 if platform.system() == "Darwin" else 1024
    return value / divisor


def _run_mode(args: argparse.Namespace) -> dict[str, Any]:
    from ghsci.indicators.builtins._accessibility_core import (
        _build_edge_index,
        _build_edge_index_tables,
        _build_rx_network,
        _build_rx_network_tables,
    )
    from ghsci.indicators.builtins.accessibility import _intersection_points
    from ghsci.spatial.network_io import (
        _build_graph_cached,
        _read_network_tables_cached,
    )

    process = psutil.Process(os.getpid())
    start_rss = process.memory_info().rss
    started = time.perf_counter()
    if args.mode == "graph":
        network = _build_graph_cached(
            str(args.nodes),
            str(args.edges),
            args.target_crs,
            args.artifact_sha,
        )
        rx_graph, kdtree, node_ids = _build_rx_network(network)
        edge_index = _build_edge_index(network, node_ids)
    else:
        network = _read_network_tables_cached(
            str(args.nodes),
            str(args.edges),
            args.target_crs,
            args.artifact_sha,
        )
        rx_graph, kdtree, node_ids = _build_rx_network_tables(network)
        edge_index = _build_edge_index_tables(network, node_ids)
    intersections = _intersection_points(
        rx_graph=rx_graph,
        kdtree=kdtree,
        intersection_count_tolerance_m=args.intersection_tolerance_m,
        graph=network,
    )
    elapsed = time.perf_counter() - started
    result = {
        "mode": args.mode,
        "seconds": elapsed,
        "rss_delta_mib": (process.memory_info().rss - start_rss) / 1024**2,
        "max_rss_mib": _max_rss_mib(),
        "nodes": rx_graph.num_nodes(),
        "undirected_edges": rx_graph.num_edges(),
        "indexed_directed_edges": len(edge_index.geoms),
        "consolidated_intersections": len(intersections),
        **_semantic_digests(rx_graph, kdtree, edge_index, intersections),
    }
    return result


def _child_command(args: argparse.Namespace, mode: str) -> list[str]:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--nodes",
        str(args.nodes.resolve()),
        "--edges",
        str(args.edges.resolve()),
        "--target-crs",
        args.target_crs,
        "--artifact-sha",
        args.artifact_sha,
        "--intersection-tolerance-m",
        str(args.intersection_tolerance_m),
        "--mode",
        mode,
    ]
    return command


def main() -> int:
    args = _parser().parse_args()
    if args.mode is not None:
        print(json.dumps(_run_mode(args), sort_keys=True))
        return 0

    results = []
    for mode in ("graph", "tables"):
        completed = subprocess.run(  # noqa: S603 - fixed interpreter/script
            _child_command(args, mode),
            check=True,
            capture_output=True,
            text=True,
        )
        results.append(json.loads(completed.stdout))
    graph, tables = results
    digest_fields = [key for key in graph if key.endswith("_sha256")]
    parity = all(graph[key] == tables[key] for key in digest_fields)
    report = {
        "schema_version": 1,
        "nodes_path": str(args.nodes.resolve()),
        "edges_path": str(args.edges.resolve()),
        "target_crs": args.target_crs,
        "intersection_tolerance_m": args.intersection_tolerance_m,
        "semantic_parity": parity,
        "speedup": graph["seconds"] / tables["seconds"],
        "rss_delta_reduction_fraction": 1
        - tables["rss_delta_mib"] / graph["rss_delta_mib"],
        "results": results,
    }
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded)
    print(encoded, end="")
    return 0 if parity else 1


if __name__ == "__main__":
    raise SystemExit(main())
