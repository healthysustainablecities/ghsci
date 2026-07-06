"""Shared synthetic street-network graphs for intersection-counting tests.

``consolidate_intersections(dead_ends=False)`` reads the precomputed
``street_count`` node attribute (as real osmnx / parquet-round-tripped graphs
carry — ``_network_io`` preserves the column) to drop dead-end nodes before
clustering, so the builders set it explicitly.
"""

from __future__ import annotations

from typing import Any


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
