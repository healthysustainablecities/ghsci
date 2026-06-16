"""Accessibility algorithm core — pure graph / Dijkstra / KDTree / interpolation.

Split out of ``accessibility.py`` so the routing math (the hardest-to-port part,
ported verbatim from the former ``AccessibilityLoader``) is unit-testable in
isolation with hand-built graphs. **Zero I/O and zero config**: no
``_network_io`` / ``settings`` / ``idl`` imports, no feature-row parsing — the
kernel layer (``accessibility``) owns loading + snapping feature rows and hands
this module plain graphs, KDTrees, and shapely points.

``numpy`` / ``rustworkx`` / ``scipy`` / the shared geometry reproject are
imported lazily inside the functions that use them, as in the original module.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import shapely.geometry
from shapely.geometry.base import BaseGeometry


@dataclass(frozen=True)
class _SPEndpoints:
    """A sample point's two edge-endpoint nodes (as rx-graph indices) plus the
    along-edge offset to each, for the legacy two-node interpolation. ``*_idx``
    is ``None`` when the stored node id isn't in the graph (defensive — the
    SamplePointLoader emits ids from this same network)."""

    n1_idx: int | None
    n2_idx: int | None
    n1_distance: float
    n2_distance: float


def _edge_length(graph: Any, u: Any, v: Any) -> float:
    """Fallback straight-line edge length (metric CRS) when the OSMnx edge dict
    lacks ``length``. Defensive — M8 NetworkLoader output always carries it."""
    u_data = graph.nodes[u]
    v_data = graph.nodes[v]
    return math.hypot(u_data["x"] - v_data["x"], u_data["y"] - v_data["y"])


def _build_rx_network(graph: Any) -> tuple[Any, Any, Any, dict[Any, int]]:
    """Convert the OSMnx MultiDiGraph into an undirected ``rustworkx.PyGraph``
    plus a KDTree over node coordinates for nearest-node lookup. Returns
    ``(rx_graph, node_coords, kdtree, nid_to_idx)`` where ``node_coords[i]`` is
    the (x, y) of the rustworkx node at index ``i`` and ``nid_to_idx`` maps the
    OSMnx node id to its rustworkx index (used by the two-node interpolation to
    resolve a sample point's stored ``n1``/``n2`` to graph indices).

    Undirected because pedestrian distances are symmetric. Edge weights are the
    OSMnx ``length`` attribute (metres in the network's metric CRS); parallel
    edges fold to the shortest length (a pedestrian wouldn't pick the longer
    parallel). Ported verbatim from the former AccessibilityLoader."""
    import numpy as np
    import rustworkx as rx
    from scipy.spatial import KDTree

    rx_graph = rx.PyGraph(multigraph=False)
    nid_to_idx: dict[Any, int] = {}
    coords: list[tuple[float, float]] = []
    for nid, data in graph.nodes(data=True):
        idx = rx_graph.add_node({"osmnx_id": nid})
        nid_to_idx[nid] = idx
        coords.append((data["x"], data["y"]))

    edge_min_len: dict[tuple[int, int], float] = {}
    for u, v, data in graph.edges(data=True):
        ui = nid_to_idx[u]
        vi = nid_to_idx[v]
        if ui == vi:
            continue
        key = (min(ui, vi), max(ui, vi))
        length = float(data.get("length", 0.0)) or _edge_length(graph, u, v)
        cur = edge_min_len.get(key)
        if cur is None or length < cur:
            edge_min_len[key] = length
    for (a, b), length in edge_min_len.items():
        rx_graph.add_edge(a, b, length)

    coords_arr = np.array(coords, dtype=float)
    kdtree = KDTree(coords_arr) if len(coords_arr) > 0 else None
    return rx_graph, coords_arr, kdtree, nid_to_idx


def _snap_points_to_nodes(
    kdtree: Any, points: list[shapely.geometry.Point]
) -> list[int]:
    """Snap each point to the nearest network-node index via the KDTree.
    ``[]`` when the network is empty (no nodes)."""
    if kdtree is None or not points:
        return []
    import numpy as np

    coords = np.array([(p.x, p.y) for p in points], dtype=float)
    _, indices = kdtree.query(coords, k=1)
    return [int(i) for i in np.atleast_1d(indices)]


def _interpolate_distance(
    endpoints: _SPEndpoints, node_distances: dict[int, float]
) -> float | None:
    """Legacy two-node distance interpolation (``setup_sp.create_full_nodes``):
    a coincident endpoint (offset 0) uses that node's nearest-destination
    distance directly; otherwise take ``min`` over the two endpoints of
    ``node_distance + along_edge_offset``. Endpoints with no destination within
    the search radius (absent from ``node_distances``) drop out; ``None`` when
    neither endpoint can reach a destination. The result is intentionally NOT
    re-clipped to the search radius — legacy keeps ``node_dist + offset`` and the
    score thresholds it downstream."""
    n1_d = (
        node_distances.get(endpoints.n1_idx) if endpoints.n1_idx is not None else None
    )
    n2_d = (
        node_distances.get(endpoints.n2_idx) if endpoints.n2_idx is not None else None
    )
    if endpoints.n1_distance == 0:
        return n1_d
    if endpoints.n2_distance == 0:
        return n2_d
    parts = []
    if n1_d is not None:
        parts.append(n1_d + endpoints.n1_distance)
    if n2_d is not None:
        parts.append(n2_d + endpoints.n2_distance)
    return min(parts) if parts else None


def _interpolate_density(
    endpoints: _SPEndpoints, node_value: dict[int, tuple[float, float]]
) -> tuple[float, float] | None:
    """Legacy two-node density interpolation (``setup_sp.process_distant_nodes``):
    a coincident endpoint (offset 0) uses that node's per-node density directly;
    otherwise the proximity-weighted mean of the two endpoints, weight
    ``wᵢ = 1 − offsetᵢ/(offset1+offset2)`` (the nearer node dominates; weights sum
    to 1). ``None`` when neither endpoint has a per-node density (so the caller can
    fall back to the nearest-node snap)."""
    v1 = node_value.get(endpoints.n1_idx) if endpoints.n1_idx is not None else None
    v2 = node_value.get(endpoints.n2_idx) if endpoints.n2_idx is not None else None
    if endpoints.n1_distance == 0:
        return v1 if v1 is not None else v2
    if endpoints.n2_distance == 0:
        return v2 if v2 is not None else v1
    if v1 is not None and v2 is not None:
        denom = endpoints.n1_distance + endpoints.n2_distance
        w1 = 1.0 - endpoints.n1_distance / denom
        w2 = 1.0 - endpoints.n2_distance / denom
        return (v1[0] * w1 + v2[0] * w2, v1[1] * w1 + v2[1] * w2)
    return v1 if v1 is not None else v2


def _batch_nearest_distance(
    *,
    rx_graph: Any,
    kdtree: Any,
    destinations: list[shapely.geometry.Point],
    max_distance_m: float,
) -> dict[int, float]:
    """Multi-source Dijkstra from destination-snapped nodes via the virtual
    super-source pattern: add a temporary node with zero-weight edges to every
    destination node, run a bounded single-source Dijkstra from it, drop the
    super-source. Returns ``{node_idx: distance_to_nearest_destination_m}`` for
    every node within ``max_distance_m``. The mutate-then-restore (try/finally)
    leaves ``rx_graph`` exactly as it was found — this producer owns its
    ``rx_graph`` (built fresh in ``_routing_structures``), so the restore is a
    correctness guard for repeated calls within one kernel, not cross-producer
    state. Ported verbatim."""
    poi_node_idxs = _snap_points_to_nodes(kdtree, destinations)
    if not poi_node_idxs:
        return {}

    super_idx = rx_graph.add_node({"super_source": True})
    super_edge_indices: list[int] = []
    for poi_idx in set(poi_node_idxs):
        edge_idx = rx_graph.add_edge(super_idx, poi_idx, 0.0)
        super_edge_indices.append(edge_idx)
    try:
        distances = _bounded_dijkstra_distances(rx_graph, [super_idx], max_distance_m)
    finally:
        for eidx in super_edge_indices:
            rx_graph.remove_edge_from_index(eidx)
        rx_graph.remove_node(super_idx)

    distances.pop(super_idx, None)
    return distances


def _reachable_nodes(
    rx_graph: Any, source_node: int, max_distance_m: float
) -> set[int]:
    """Bounded single-source Dijkstra; node indices reachable within
    ``max_distance_m`` (inclusive)."""
    return set(_bounded_dijkstra_distances(rx_graph, [source_node], max_distance_m))


def _bounded_dijkstra_distances(
    rx_graph: Any, sources: list[int], cutoff: float
) -> dict[int, float]:
    """Bounded multi-source Dijkstra: ``{node_idx: distance}`` for every node
    discovered at distance <= ``cutoff``. Vertices beyond the cutoff raise
    ``PruneSearch`` so the search ends naturally. Ported verbatim."""
    import rustworkx as rx
    from rustworkx.visit import DijkstraVisitor, PruneSearch

    class _CutoffVisitor(DijkstraVisitor):
        def __init__(self, cutoff: float) -> None:
            self.cutoff = cutoff
            self.distances: dict[int, float] = {}

        def discover_vertex(self, v: int, distance: float) -> None:
            if distance > self.cutoff:
                raise PruneSearch
            self.distances[int(v)] = float(distance)

    visitor = _CutoffVisitor(cutoff=cutoff)
    rx.dijkstra_search(rx_graph, sources, lambda w: float(w), visitor)
    return visitor.distances


def _reproject(geom: BaseGeometry, *, src_crs: str, dst_crs: str) -> Any:
    """Reproject a shapely geometry (cached Transformer per CRS pair; no-op when
    the CRSes match) — the single shared impl in ``loaders.builtins._geo``."""
    from ghsci.loaders.builtins._geo import reproject

    return reproject(geom, src_crs=src_crs, dst_crs=dst_crs)


__all__ = [
    "_SPEndpoints",
    "_batch_nearest_distance",
    "_bounded_dijkstra_distances",
    "_build_rx_network",
    "_edge_length",
    "_interpolate_density",
    "_interpolate_distance",
    "_reachable_nodes",
    "_reproject",
    "_snap_points_to_nodes",
]
