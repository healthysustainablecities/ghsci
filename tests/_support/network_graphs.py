"""Shared synthetic street-network graphs for intersection-counting tests.

``consolidate_intersections(dead_ends=False)`` reads the precomputed
``street_count`` node attribute (as real osmnx / parquet-round-tripped graphs
carry — ``_network_io`` preserves the column) to drop dead-end nodes before
clustering, so the builders set it explicitly.
"""

from __future__ import annotations

import math
from typing import Any


def rx_primitives_from_graph(graph: Any) -> tuple[Any, Any, dict[Any, int]]:
    """``(rx_graph, kdtree, nid_to_idx)`` for a NetworkX MultiDiGraph.

    Test scaffolding, and deliberately not a production function any more. The
    engine builds its routing primitives from canonical ``network_v1`` tables
    (``_build_rx_network_tables``); this exists only because
    ``_intersection_points`` still accepts an OSMnx graph for artifacts that
    predate those tables, and the tests covering that branch need rx primitives
    over the same nodes to pass alongside it.

    It was ``_accessibility_core._build_rx_network``, kept in the shipped module
    long after nothing shipped called it — a second implementation of the graph
    build that only the test suite exercised, which is how a test suite ends up
    certifying a path production never takes.
    """
    import numpy as np
    import rustworkx as rx
    from scipy.spatial import KDTree

    rx_graph = rx.PyGraph(multigraph=False)
    nid_to_idx: dict[Any, int] = {}
    coords: list[tuple[float, float]] = []
    for nid, data in graph.nodes(data=True):
        nid_to_idx[nid] = rx_graph.add_node({"osmnx_id": nid})
        coords.append((data["x"], data["y"]))

    edge_min_len: dict[tuple[int, int], float] = {}
    for u, v, data in graph.edges(data=True):
        ui, vi = nid_to_idx[u], nid_to_idx[v]
        if ui == vi:
            continue
        key = (min(ui, vi), max(ui, vi))
        length = float(data.get("length", 0.0)) or math.dist(
            (graph.nodes[u]["x"], graph.nodes[u]["y"]),
            (graph.nodes[v]["x"], graph.nodes[v]["y"]),
        )
        current = edge_min_len.get(key)
        if current is None or length < current:
            edge_min_len[key] = length
    for (a, b), length in edge_min_len.items():
        rx_graph.add_edge(a, b, length)

    coords_arr = np.asarray(coords, dtype=float).reshape(-1, 2)
    return rx_graph, (KDTree(coords_arr) if len(coords_arr) else None), nid_to_idx


def two_centre_cluster_graph(origin: tuple[float, float] = (0.0, 0.0)) -> Any:
    """Two street intersections 8 m apart (each: 3 leaf spokes + the
    connecting edge), leaves 100 m out, in a metric CRS. Under the published
    12 m consolidation the two centres merge into ONE intersection (cluster
    centroid at their midpoint); under ``tolerance=None`` they count as two
    degree-≥3 nodes. ``origin`` offsets every coordinate (e.g. to place the
    cluster inside a specific test region)."""
    import networkx as nx

    ox_, oy = origin
    graph = nx.MultiDiGraph()
    graph.graph["crs"] = "EPSG:3857"
    nodes = [
        (0, 0.0, 0.0, 4),  # centre A
        (1, 8.0, 0.0, 4),  # centre B — 8 m from A (< 12 m tolerance)
        (2, -100.0, 0.0, 1),
        (3, 0.0, 100.0, 1),
        (4, 0.0, -100.0, 1),
        (5, 108.0, 0.0, 1),
        (6, 8.0, 100.0, 1),
        (7, 8.0, -100.0, 1),
    ]
    for nid, x, y, sc in nodes:
        graph.add_node(nid, x=x + ox_, y=y + oy, street_count=sc)
    for u, v in [(0, 1), (0, 2), (0, 3), (0, 4), (1, 5), (1, 6), (1, 7)]:
        graph.add_edge(u, v, length=100.0)
    return graph
