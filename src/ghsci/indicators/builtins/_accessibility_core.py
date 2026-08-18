"""Accessibility algorithm core — pure graph / Dijkstra / KDTree / interpolation.

Split out of ``accessibility.py`` so the routing math (the hardest-to-port part,
ported verbatim from the former ``AccessibilityLoader``) is unit-testable in
isolation with hand-built graphs. **Zero I/O and zero config**: no
network-IO (``ghsci.spatial.network_io``) / ``settings`` / ``idl`` imports, no feature-row parsing — the
kernel layer (``accessibility``) owns loading + snapping feature rows and hands
this module plain graphs, KDTrees, and shapely points.

``numpy`` / ``rustworkx`` / ``scipy`` / the shared geometry reproject are
imported lazily inside the functions that use them, as in the original module.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import shapely.geometry
from shapely.geometry.base import BaseGeometry

_log = logging.getLogger("ghsci.indicators.accessibility_core")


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


def _build_rx_network(graph: Any) -> tuple[Any, Any, dict[Any, int]]:
    """Convert the OSMnx MultiDiGraph into an undirected ``rustworkx.PyGraph``
    plus a KDTree over node coordinates for nearest-node lookup. Returns
    ``(rx_graph, kdtree, nid_to_idx)``, where ``nid_to_idx`` maps the OSMnx node id to
    its rustworkx index (used by the two-node interpolation to resolve a sample point's
    stored ``n1``/``n2`` to graph indices).

    The node-coordinate array is NOT returned: it exists only to build the KDTree, no
    caller ever consumed it, and the same coordinates stay reachable as ``kdtree.data``
    (which is how ``_intersection_points`` reads them).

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
    return rx_graph, kdtree, nid_to_idx


def _build_rx_network_tables(tables: Any) -> tuple[Any, Any, dict[Any, int]]:
    """Build routing primitives directly from canonical ``network_v1`` tables.

    This is scientifically equivalent to :func:`_build_rx_network` but avoids
    the intermediate OSMnx/NetworkX object, which duplicates every node and
    directed edge into Python dictionaries before they are immediately folded
    into the undirected rustworkx graph.
    """
    import numpy as np
    import rustworkx as rx
    from scipy.spatial import KDTree

    rx_graph = rx.PyGraph(multigraph=False)
    nid_to_idx: dict[Any, int] = {}
    coords: list[tuple[float, float]] = []
    node_xy: dict[Any, tuple[float, float]] = {}
    for row in tables.nodes.itertuples(index=False):
        xy = (float(row.x), float(row.y))
        idx = rx_graph.add_node({"osmnx_id": row.osmid})
        nid_to_idx[row.osmid] = idx
        node_xy[row.osmid] = xy
        coords.append(xy)

    edge_min_len: dict[tuple[int, int], float] = {}
    for row in tables.edges.itertuples(index=False):
        ui = nid_to_idx.get(row.u)
        vi = nid_to_idx.get(row.v)
        if ui is None or vi is None or ui == vi:
            continue
        key = (min(ui, vi), max(ui, vi))
        length = float(row.length or 0.0)
        if length == 0.0:
            u_xy = node_xy[row.u]
            v_xy = node_xy[row.v]
            length = math.hypot(u_xy[0] - v_xy[0], u_xy[1] - v_xy[1])
        current = edge_min_len.get(key)
        if current is None or length < current:
            edge_min_len[key] = length
    for (a, b), length in edge_min_len.items():
        rx_graph.add_edge(a, b, length)

    coords_arr = np.asarray(coords, dtype=float).reshape(-1, 2)
    kdtree = KDTree(coords_arr) if len(coords_arr) > 0 else None
    return rx_graph, kdtree, nid_to_idx


def _snap_points_to_nodes(
    kdtree: Any, points: list[shapely.geometry.Point]
) -> list[int]:
    """Snap each point to the nearest network-node index via the KDTree.
    ``[]`` when the network is empty (no nodes).

    **Origins only.** A sample point is generated ON the network, so its nearest node is
    genuinely where it sits, and ``_interpolate_distance`` charges the along-edge offset
    from there. A DESTINATION is off-network and must snap to the nearest EDGE instead —
    see ``_snap_points_to_edges``."""
    if kdtree is None or not points:
        return []
    import numpy as np

    coords = np.array([(p.x, p.y) for p in points], dtype=float)
    _, indices = kdtree.query(coords, k=1)
    return [int(i) for i in np.atleast_1d(indices)]


@dataclass(frozen=True)
class _DestSnap:
    """A destination snapped to its nearest network EDGE: the edge's two endpoint nodes
    plus the along-edge walk from each of them to the destination's projection point.

    The exact mirror of ``_SPEndpoints`` on the origin side — and of legacy's
    ``n1``/``n2``/``n1_distance``/``n2_distance`` columns, which it reproduces."""

    n1_idx: int
    n2_idx: int
    n1_distance: float
    n2_distance: float


@dataclass(frozen=True)
class _EdgeIndex:
    """An STRtree over the network's edge GEOMETRIES, plus each edge's endpoint node
    indices and length. Backs the destination edge-snap and the entry-point proximity
    gate. ``tree is None`` when the network has no edges."""

    tree: Any
    geoms: list[Any]
    endpoints: list[tuple[int, int]]
    lengths: list[float]


#: Where the per-graph edge index is cached (see ``_build_edge_index``).
_EDGE_INDEX_CACHE_KEY = "_ghsci_edge_index"


def _build_edge_index(graph: Any, nid_to_idx: dict[Any, int]) -> _EdgeIndex:
    """Index the network's edges by geometry, for nearest-EDGE destination snapping.

    Each entry records the edge's geometry (the true polyline — OSMnx keeps it on
    simplified edges; a straight u→v line otherwise), its two endpoint node indices, and
    its length. Geometry is oriented so that ``endpoints[i][0]`` is the node the
    LINESTRING starts at — OSMnx normally emits u→v but does not guarantee it, and a
    reversed geometry would silently swap the two offsets.

    **Offsets are PLANAR metres in the network's stored CRS; the routing weights are the
    OSMnx GEODESIC ``length`` attribute.** The two units differ — ``ox.project_graph`` does
    not recompute ``length`` after projecting. On Las Palmas (EPSG:5635, an equal-area LAEA
    ~3000 km off its origin) ``geom.length / length`` spans 0.963–1.037, so a 23 m offset
    carries ~±0.9 m of projection error. This is DELIBERATE: legacy mixes the identical two
    units (``ghsci.py`` takes offsets from ``ST_LineSubstring`` in the project SRID while
    pgRouting costs edges on ``e.length``), and reproducing its numbers means reproducing
    its unit system. Recomputing ``length`` from the projected geometry is the obvious
    "cleanup" and would silently move every distance in the study.

    **Memoized on the graph.** ``_routing_structures`` runs once per producer (~10 of
    them share one compute run), and an STRtree over a city's ~62k edges costs ~0.35 s to
    build — 3.5 s of pure rebuild on a 56 s indicator run. The graph object is already
    memoized at the artifact-content level (``ghsci.spatial.network_io``), and the node indices
    ``_build_rx_network`` assigns are deterministic (``graph.nodes()`` iteration order),
    so one index stays valid for every rebuild over that graph."""
    cached = graph.graph.get(_EDGE_INDEX_CACHE_KEY)
    if cached is not None:
        return cached  # type: ignore[no-any-return]

    import shapely
    from shapely.geometry import LineString

    geoms: list[Any] = []
    endpoints: list[tuple[int, int]] = []
    lengths: list[float] = []
    for u, v, data in graph.edges(data=True):
        ui = nid_to_idx.get(u)
        vi = nid_to_idx.get(v)
        if ui is None or vi is None or ui == vi:
            continue
        u_xy = (graph.nodes[u]["x"], graph.nodes[u]["y"])
        v_xy = (graph.nodes[v]["x"], graph.nodes[v]["y"])
        geom = data.get("geometry")
        # A multi-part geometry has no ``.coords`` (osmnx's
        # ``consolidate_intersections`` can emit MultiLineString — ``spatial.network_io`` already
        # guards its WRITE path against the same shape), so fall back to the straight u→v
        # line exactly as for a missing or degenerate geometry.
        if geom is None or geom.geom_type != "LineString" or geom.length == 0:
            geom = LineString([u_xy, v_xy])
        # Orient: whichever endpoint the geometry actually starts at is n1.
        first = geom.coords[0]
        if math.dist(first, u_xy) > math.dist(first, v_xy):
            ui, vi = vi, ui
        geoms.append(geom)
        endpoints.append((ui, vi))
        lengths.append(float(geom.length))
    tree = shapely.STRtree(geoms) if geoms else None
    index = _EdgeIndex(tree=tree, geoms=geoms, endpoints=endpoints, lengths=lengths)
    graph.graph[_EDGE_INDEX_CACHE_KEY] = index
    return index


def _build_edge_index_tables(tables: Any, nid_to_idx: dict[Any, int]) -> _EdgeIndex:
    """Build the destination-snap STRtree directly from network tables."""
    import shapely
    from shapely.geometry import LineString

    node_xy = {
        row.osmid: (float(row.x), float(row.y))
        for row in tables.nodes.itertuples(index=False)
    }
    geoms: list[Any] = []
    endpoints: list[tuple[int, int]] = []
    lengths: list[float] = []
    for row in tables.edges.itertuples(index=False):
        ui = nid_to_idx.get(row.u)
        vi = nid_to_idx.get(row.v)
        u_xy = node_xy.get(row.u)
        v_xy = node_xy.get(row.v)
        if ui is None or vi is None or ui == vi or u_xy is None or v_xy is None:
            continue
        geom = row.geometry
        if geom is None or geom.geom_type != "LineString" or geom.length == 0:
            geom = LineString([u_xy, v_xy])
        first = geom.coords[0]
        if math.dist(first, u_xy) > math.dist(first, v_xy):
            ui, vi = vi, ui
        geoms.append(geom)
        endpoints.append((ui, vi))
        lengths.append(float(geom.length))
    tree = shapely.STRtree(geoms) if geoms else None
    return _EdgeIndex(tree=tree, geoms=geoms, endpoints=endpoints, lengths=lengths)


def _snap_points_to_edges(
    edge_index: _EdgeIndex, points: list[shapely.geometry.Point]
) -> list[_DestSnap]:
    """Snap each destination to its nearest network EDGE, returning the edge's two
    endpoint nodes and the along-edge walk from each to the projection point.

    This is the legacy/pgRouting model (``ghsci.add_nearest_node_associations``:
    ``ST_ClosestPoint`` on the nearest edge by ``<->``, offsets via ``ST_LineSubstring``).
    The perpendicular hop from the destination onto the line (legacy's
    ``match_point_distance``) is NOT charged — only the walk ALONG the street."""
    if edge_index.tree is None or not points:
        return []
    import numpy as np

    nearest = np.atleast_1d(edge_index.tree.nearest(points))
    snaps: list[_DestSnap] = []
    for pt, ei in zip(points, nearest, strict=True):
        i = int(ei)
        geom = edge_index.geoms[i]
        n1, n2 = edge_index.endpoints[i]
        along = float(geom.project(pt))
        snaps.append(
            _DestSnap(
                n1_idx=n1,
                n2_idx=n2,
                n1_distance=max(0.0, along),
                n2_distance=max(0.0, edge_index.lengths[i] - along),
            )
        )
    return snaps


def _points_near_network(
    edge_index: _EdgeIndex,
    points: list[shapely.geometry.Point],
    max_distance_m: float,
) -> list[shapely.geometry.Point]:
    """The subset of ``points`` lying within ``max_distance_m`` of a network edge.

    Legacy's open-space entry-point gate (``_06``: ``ST_DWithin(n.geom, l.geom, 30)``): a
    boundary point far from any street is not a usable park entrance, and admitting it
    lets a park be "reached" at whatever its nearest node happens to be. Points only — the
    gate is not applied to POI/pt_stop destinations, which legacy snaps unconditionally."""
    if edge_index.tree is None or not points:
        return []
    import numpy as np

    nearest = np.atleast_1d(edge_index.tree.nearest(points))
    return [
        pt
        for pt, ei in zip(points, nearest, strict=True)
        if edge_index.geoms[int(ei)].distance(pt) <= max_distance_m
    ]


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
    edge_index: _EdgeIndex,
    destinations: list[shapely.geometry.Point],
    max_distance_m: float,
) -> dict[int, float]:
    """Multi-source Dijkstra to the nearest destination, **charging the last leg**.

    Each destination snaps to its nearest network EDGE and seeds the virtual super-source
    with TWO edges — one to each endpoint node, weighted by the along-edge walk from that
    node to the destination's projection. Dijkstra from the super-source therefore yields,
    for every node ``N``::

        dist(N) = min over destinations d, over d's endpoints (n, offset) of
                  [ offset + network_distance(n -> N) ]

    which is exactly legacy's ``MIN(l.dist + p.offset)`` (``setup_sp._dist_from_lookup``).

    This REPLACES a zero-cost nearest-NODE seed. That model came from pandana
    (``network.set_pois`` assigns each POI to its nearest node for free) and legacy used it
    too until it moved to pgRouting (#612/#653). Seeding free meant a destination cost
    nothing to reach once you stood at its node — understating every distance by the walk
    along the street to its door: a median of 23 m for a PT stop, 52 m for a large park
    (whose long coastal/ravine perimeters sit far from any intersection). That is the whole
    of the +1 % on the GTFS access scores and the +16.5 % on ``open_space_large``.

    Offsets are folded with MIN per node: ``rx.PyGraph(multigraph=False)`` REPLACES a
    duplicate edge rather than keeping both, so two destinations seeding the same node must
    be reduced here or one silently overwrites the other.

    ``max_distance_m`` now bounds ``offset + network_distance``, whereas legacy bounds
    ``pgr_drivingDistance`` on the network distance ALONE and adds the offset afterwards —
    so v2's effective reach from a destination is ``max_distance_m − offset``. Score-neutral
    for any ``max_distance_m >= threshold_m`` (shipped: 1500 vs 500): everything v2 prunes
    had a legacy value ``> max_distance_m >= threshold_m``, which scores 0 either way, as
    does the NULL. It is observable only in raw ``sp_distance_*_m`` values inside the band
    ``(max_distance_m, max_distance_m + offset]``, which no rollup consumes.

    The mutate-then-restore (try/finally) leaves ``rx_graph`` exactly as it was found."""
    snaps = _snap_points_to_edges(edge_index, destinations)
    if not snaps:
        return {}

    seed_offsets: dict[int, float] = {}
    for snap in snaps:
        for node_idx, offset in (
            (snap.n1_idx, snap.n1_distance),
            (snap.n2_idx, snap.n2_distance),
        ):
            current = seed_offsets.get(node_idx)
            if current is None or offset < current:
                seed_offsets[node_idx] = offset

    super_idx = rx_graph.add_node({"super_source": True})
    super_edge_indices: list[int] = []
    for node_idx, offset in seed_offsets.items():
        super_edge_indices.append(rx_graph.add_edge(super_idx, node_idx, offset))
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
    ``max_distance_m`` (inclusive).

    Kept for one-off lookups. When many sources are needed at once — the density
    pass wants ~5 000 — ``_reachable_nodes_batch`` is an order of magnitude
    faster; see its docstring for why.
    """
    return set(_bounded_dijkstra_distances(rx_graph, [source_node], max_distance_m))


#: Cap on the per-chunk distance matrix scipy materialises, in float64 entries.
#: 4M entries = 32 MB, which keeps the working set comfortable while leaving the
#: chunk wide enough to amortise the call. The chunk narrows automatically as the
#: graph grows, so a large region trades batch width for memory rather than
#: allocating an unbounded matrix.
_REACH_BATCH_ENTRIES = 4_000_000


def _reachable_nodes_batch(
    rx_graph: Any, sources: list[int], max_distance_m: float
) -> dict[int, set[int]]:
    """``{source: reachable node indices}`` for many sources at once.

    Same answer as calling :func:`_reachable_nodes` per source, an order of
    magnitude faster, because it never crosses the Python boundary mid-search.
    ``rx.dijkstra_search`` runs in Rust but calls back into Python once per
    discovered vertex (the cutoff visitor) and once per edge relaxation (the cost
    function); at ~200 discovered nodes per search that is millions of callbacks
    per density pass, and the callbacks — not the algorithm — are the cost.
    ``scipy.sparse.csgraph.dijkstra`` takes the whole source chunk into C and
    returns a distance matrix, with ``limit`` doing the same pruning the visitor
    did.

    Measured on the real Las-Palmas-scale network (5 041 nodes, 9 940 edges,
    5 029 sources, 1 000 m cutoff): 766ms -> 86ms (8.9x), reachable sets
    identical for every source, and every one of the 29 400 published density
    values bit-for-bit unchanged. Batching is what wins — one source per scipy
    call is only 1.6x — hence the caller collects its distinct nodes up front.

    scipy is already a dependency of this module (it supplies the KDTree), so
    this adds no new one. rustworkx stays the engine for
    ``_bounded_dijkstra_distances``, whose caller needs distance *values* rather
    than a reachable set.
    """
    if not sources:
        return {}
    import numpy as np

    out: dict[int, set[int]] = {}
    for block_sources, block_targets in iter_reachable_pair_blocks(
        rx_graph, sources, max_distance_m
    ):
        # `limit` leaves unreachable entries as inf, so the comparison inside the
        # block iterator is what selects the reachable set — inclusive, as the
        # visitor was.
        boundaries = np.flatnonzero(np.diff(block_sources)) + 1
        for chunk_sources, chunk_targets in zip(
            np.split(block_sources, boundaries),
            np.split(block_targets, boundaries),
            strict=True,
        ):
            if chunk_sources.size:
                out[int(chunk_sources[0])] = set(chunk_targets.tolist())
    for source in sources:
        # A source with no edges at all emits no pairs; it still reaches itself.
        out.setdefault(int(source), {int(source)})
    return out


def _reach_edge_arrays(rx_graph: Any) -> tuple[Any, Any, Any] | None:
    """``(rows, cols, weights)`` for the graph's edges, or ``None`` if it has
    none. One entry per edge — the direction the PyGraph stored it in."""
    import numpy as np

    edges = rx_graph.weighted_edge_list()
    if not edges:
        return None
    rows = np.empty(len(edges), dtype=np.int32)
    cols = np.empty(len(edges), dtype=np.int32)
    data = np.empty(len(edges), dtype=np.float64)
    for i, (u, v, weight) in enumerate(edges):
        rows[i] = u
        cols[i] = v
        data[i] = float(weight)
    return rows, cols, data


def _reach_csr(rx_graph: Any) -> Any:
    """The undirected CSR adjacency the bounded searches run over, or ``None``
    when the graph has no edges."""
    from scipy.sparse import coo_matrix

    arrays = _reach_edge_arrays(rx_graph)
    if arrays is None:
        return None
    rows, cols, data = arrays
    n_nodes = rx_graph.num_nodes()
    # Upper triangle only; ``directed=False`` makes scipy read it both ways,
    # matching the undirected PyGraph the pedestrian network is built as.
    return coo_matrix((data, (rows, cols)), shape=(n_nodes, n_nodes)).tocsr()


#: Tile side, as a multiple of the search cutoff, for the neighbourhood-local
#: searches below. The halo a tile must carry IS the cutoff, so a tile smaller
#: than the cutoff pays for more halo than tile; 2x keeps the subgraph a few
#: thousand nodes on a real street network while amortising its construction
#: over every source in the tile.
_TILE_SPAN_FACTOR = 2.0

#: Below this many nodes the whole-graph search is already cheap, and the tiling
#: bookkeeping would cost more than it saves.
_TILING_MIN_NODES = 20_000

#: How far the halo may stretch past the cutoff before tiling stops being worth
#: it. A graph whose edge weights disagree with its coordinates by more than
#: this is either in the wrong units or carries shortcut edges, and the halo it
#: would need is most of the city — take the whole-graph search instead of a
#: subgraph that is no smaller. (London measures 1.003.)
_MAX_HALO_SLACK = 1.5


def _tile_keys(coords: Any, tile_m: float) -> Any:
    import numpy as np

    return np.floor(np.asarray(coords, dtype=float) / tile_m).astype(np.int64)


def _bucket_nodes(keys: Any) -> dict[tuple[int, int], Any]:
    """``{tile key: node indices}`` — one pass over the graph, reused by every
    tile, so no per-tile scan of the full node set.

    Grouping goes through the INVERSE index rather than a pre-sort plus
    ``return_index``: ``np.unique(axis=0)`` orders its output rows by its own
    lexicographic rule, so any partition built from a separately sorted copy
    lines the slices up against the wrong keys — silently, and only for some
    tiles (it dropped 255 of ~54k pairs on a 40x40 grid before this).
    """
    import numpy as np

    unique, inverse = np.unique(keys, axis=0, return_inverse=True)
    inverse = np.ravel(inverse)
    order = np.argsort(inverse, kind="stable")
    starts = np.searchsorted(inverse[order], np.arange(len(unique)))
    bounds = np.append(starts, len(order))
    return {
        (int(key[0]), int(key[1])): np.sort(order[bounds[i] : bounds[i + 1]])
        for i, key in enumerate(unique)
    }


def _subgraph_csr(
    edges: tuple[Any, Any, Any],
    keep: Any,
    n_nodes: int,
    edge_subset: Any = None,
) -> tuple[Any, Any]:
    """CSR over ``keep`` only, plus the global->local lookup.

    Built from the EDGE ARRAYS (both endpoints must be kept), not by slicing the
    full CSR: the adjacency stores each undirected edge once, so row-slicing
    keeps whichever direction it happened to be stored in and silently loses the
    other half of the graph.

    ``edge_subset`` pre-selects the edges worth testing. Without it this scans
    every edge in the region once per tile — 1.7 M edges x ~285 tiles on London,
    which is the same "work proportional to the whole city" mistake the tiling
    exists to remove, just moved from the search to its setup.
    """
    import numpy as np
    from scipy.sparse import coo_matrix

    rows, cols, data = edges
    if edge_subset is not None:
        rows = rows[edge_subset]
        cols = cols[edge_subset]
        data = data[edge_subset]
    lookup = np.full(n_nodes, -1, dtype=np.int32)
    lookup[keep] = np.arange(keep.size, dtype=np.int32)
    local_rows = lookup[rows]
    local_cols = lookup[cols]
    mask = (local_rows >= 0) & (local_cols >= 0)
    return (
        coo_matrix(
            (data[mask], (local_rows[mask], local_cols[mask])),
            shape=(keep.size, keep.size),
        ).tocsr(),
        lookup,
    )


def iter_reachable_pair_blocks(
    rx_graph: Any,
    sources: list[int],
    max_distance_m: float,
    *,
    node_coords: Any = None,
    max_workers: int | None = None,
) -> Iterator[tuple[Any, Any]]:
    """Yield ``(source_ids, reached_node_ids)`` int32 arrays, one pair per block.

    The same bounded searches as :func:`_reachable_nodes_batch`, but the reachable
    set is never turned into Python objects: ``np.nonzero`` over the block's
    distance matrix produces the pairs columnar, so a consumer that wants to
    reduce them relationally can hand them straight to Arrow.

    That matters at city scale — Turin's density pass produces 27.6 M pairs, which
    cost ~2.6 GB as ``dict[int, set[int]]`` and a bounded Arrow working set this
    way. Memory stays proportional to one block (``_REACH_BATCH_ENTRIES``), not to
    the whole city.

    Sources within a block are emitted in ascending block order, so a consumer may
    treat each yielded pair of arrays as already grouped by source.

    ``node_coords`` (node-indexed metric x/y) switches on the neighbourhood-local
    search: without it, scipy materialises a distance row over EVERY node in the
    graph for every source, so a 1.6 km neighbourhood costs time proportional to
    the whole city. Measured with the cutoff and source count held constant:
    56 µs per source at 10 k nodes, 1,969 µs at 624 k, while the pairs actually
    found stayed flat — which is why London's density pass (622,635 nodes) ran
    for ~25 minutes and held ~13 GB before it was killed.
    """
    if not sources:
        return
    import numpy as np

    source_ids = np.asarray(sources, dtype=np.int32)
    edges = _reach_edge_arrays(rx_graph)
    if edges is None:
        # No edges: each source reaches only itself (distance 0 <= cutoff).
        yield source_ids, source_ids
        return
    n_nodes = rx_graph.num_nodes()
    coords = None if node_coords is None else np.asarray(node_coords, dtype=float)
    # A graph that gained nodes after the coordinates were taken (the distance
    # producers' super-source mutation) cannot be tiled by them.
    if (
        coords is not None
        and coords.shape[0] == n_nodes
        and n_nodes >= _TILING_MIN_NODES
        and _halo_slack(edges, coords) <= _MAX_HALO_SLACK
    ):
        yield from _iter_local_pair_blocks(
            edges,
            coords=coords,
            sources=source_ids,
            n_nodes=n_nodes,
            max_distance_m=max_distance_m,
            max_workers=max_workers,
        )
        return
    yield from _iter_whole_graph_pair_blocks(
        edges,
        sources=source_ids,
        n_nodes=n_nodes,
        max_distance_m=max_distance_m,
    )


def _iter_whole_graph_pair_blocks(
    edges: tuple[Any, Any, Any],
    *,
    sources: Any,
    n_nodes: int,
    max_distance_m: float,
) -> Iterator[tuple[Any, Any]]:
    """Bounded searches against the whole adjacency — correct at any size, and
    the cheapest thing to do when the graph is small enough not to care."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import dijkstra as _sp_dijkstra

    rows_e, cols_e, data_e = edges
    csr = coo_matrix((data_e, (rows_e, cols_e)), shape=(n_nodes, n_nodes)).tocsr()
    chunk = max(1, min(len(sources), _REACH_BATCH_ENTRIES // max(1, n_nodes)))
    for start in range(0, len(sources), chunk):
        block = sources[start : start + chunk]
        distances = np.atleast_2d(
            _sp_dijkstra(csr, directed=False, indices=block, limit=max_distance_m)
        )
        rows, cols = np.nonzero(distances <= max_distance_m)
        if rows.size == 0:
            continue
        yield (
            block[rows].astype(np.int32, copy=False),
            cols.astype(np.int32, copy=False),
        )


def _halo_slack(edges: tuple[Any, Any, Any], coords: Any) -> float:
    """How far a path can reach in the PLANE per metre of network distance.

    The halo argument assumes an edge never spans more ground than its own
    weight. Real networks miss that by a hair — London's edge lengths and node
    coordinates disagree by up to 0.3% (they are computed in slightly different
    ways), and a halo of exactly the cutoff dropped 53 of 1,296,559 pairs on
    that data, because a node just past the boundary was genuinely reachable.

    So measure the worst edge instead of assuming: with ``euclid <= K * weight``
    for every edge, the triangle inequality bounds a path of length ``d`` to
    ``K * d`` of ground, and a halo of ``K * cutoff`` cannot omit a reachable
    node. Zero/negative weights make the ratio meaningless — return ``inf`` so
    the caller keeps the whole-graph search rather than guessing.
    """
    import numpy as np

    rows, cols, data = edges
    if rows.size == 0:
        return 1.0
    if not np.all(data > 0):
        return float("inf")
    span = np.hypot(
        coords[rows, 0] - coords[cols, 0], coords[rows, 1] - coords[cols, 1]
    )
    return max(1.0, float(np.max(span / data)))


def _local_tile_pairs(
    edges: tuple[Any, Any, Any],
    *,
    keep: Any,
    block: Any,
    n_nodes: int,
    max_distance_m: float,
    edge_subset: Any = None,
) -> list[tuple[Any, Any]]:
    """One tile's pairs, searched inside its own subgraph.

    Exact, not an approximation: an edge spans at most ``_halo_slack`` metres of
    ground per metre of its own weight, so a path of at most ``max_distance_m``
    from a source in the tile ends within ``slack * max_distance_m`` of it in
    the plane — inside the halo ``keep`` carries. The subgraph can only omit
    nodes the search would never have settled.

    The subgraph is built ONCE and every chunk of sources reuses it: assembling
    it costs a pass over the region's full edge arrays, which would otherwise be
    repaid per chunk rather than per tile.
    """
    import numpy as np
    from scipy.sparse.csgraph import dijkstra as _sp_dijkstra

    sub, lookup = _subgraph_csr(edges, keep, n_nodes, edge_subset)
    local_sources = lookup[block]
    # Same per-call ceiling as the whole-graph path: scipy returns a dense
    # (sources x subgraph) matrix, so a tile that searched all its sources at
    # once would allocate hundreds of MB and give back the win the smaller
    # subgraph just bought.
    chunk = max(1, _REACH_BATCH_ENTRIES // max(1, keep.size))
    out: list[tuple[Any, Any]] = []
    for start in range(0, block.size, chunk):
        sources_chunk = local_sources[start : start + chunk]
        distances = np.atleast_2d(
            _sp_dijkstra(
                sub, directed=False, indices=sources_chunk, limit=max_distance_m
            )
        )
        rows, cols = np.nonzero(distances <= max_distance_m)
        if rows.size == 0:
            continue
        out.append(
            (
                block[start : start + chunk][rows].astype(np.int32, copy=False),
                keep[cols].astype(np.int32, copy=False),
            )
        )
    return out


def _iter_local_pair_blocks(
    edges: tuple[Any, Any, Any],
    *,
    coords: Any,
    sources: Any,
    n_nodes: int,
    max_distance_m: float,
    max_workers: int | None,
) -> Iterator[tuple[Any, Any]]:
    """Bounded searches against a per-tile subgraph instead of the whole city.

    Sources are grouped by tile; each tile searches a subgraph holding its own
    nodes plus a halo of ``max_distance_m``, so the cost of a source tracks its
    neighbourhood rather than the region. Tiles are independent, so they also
    parallelise — across PROCESSES, since scipy's dijkstra holds the GIL for
    enough of its work that threads measured only ~2x on 16 cores.
    """
    import numpy as np

    halo_m = max_distance_m * _halo_slack(edges, coords)
    tile_m = max_distance_m * _TILE_SPAN_FACTOR
    keys = _tile_keys(coords, tile_m)
    buckets = _bucket_nodes(keys)
    # Edges are bucketed by the tile of their FIRST endpoint. An edge with both
    # endpoints inside a tile's halo necessarily has that endpoint inside it
    # too, so gathering the same tile neighbourhood collects every edge the
    # subgraph can contain — without re-reading the region's whole edge list per
    # tile.
    edge_buckets = _bucket_nodes(keys[edges[0]])
    halo = int(np.ceil(halo_m / tile_m))
    source_keys = keys[sources]
    unique_keys, inverse = np.unique(source_keys, axis=0, return_inverse=True)
    inverse = np.ravel(inverse)

    tasks: list[tuple[Any, Any, Any]] = []
    for group, key in enumerate(unique_keys):
        block = sources[inverse == group]
        if block.size == 0:
            continue
        kx, ky = int(key[0]), int(key[1])
        offsets = [
            (kx + dx, ky + dy)
            for dx in range(-halo, halo + 1)
            for dy in range(-halo, halo + 1)
        ]
        keep = np.sort(np.concatenate([buckets[o] for o in offsets if o in buckets]))
        nearby_edges = [edge_buckets[o] for o in offsets if o in edge_buckets]
        edge_subset = (
            np.concatenate(nearby_edges)
            if nearby_edges
            else np.empty(0, dtype=np.int64)
        )
        tasks.append((keep, block, edge_subset))

    workers = _reach_worker_count(max_workers, len(tasks))
    if workers <= 1:
        for keep, block, edge_subset in tasks:
            yield from _local_tile_pairs(
                edges,
                keep=keep,
                block=block,
                n_nodes=n_nodes,
                max_distance_m=max_distance_m,
                edge_subset=edge_subset,
            )
        return

    # Spawning can fail for reasons that have nothing to do with this search —
    # the spawn start method re-imports the caller's __main__, which raises for
    # any caller that is not main-guarded, and a sandbox may forbid subprocesses
    # outright. None of that is worth failing an indicator over: fall back to
    # the serial path, which computes exactly the same pairs.
    try:
        from concurrent.futures import ProcessPoolExecutor

        with ProcessPoolExecutor(
            max_workers=workers,
            initializer=_reach_worker_init,
            initargs=(edges, n_nodes, max_distance_m),
        ) as pool:
            for blocks in pool.map(_reach_worker_tile, tasks, chunksize=1):
                yield from blocks
        return
    except Exception:
        _log.warning(
            "parallel neighbourhood search unavailable; falling back to serial",
            exc_info=True,
        )
    for keep, block, edge_subset in tasks:
        yield from _local_tile_pairs(
            edges,
            keep=keep,
            block=block,
            n_nodes=n_nodes,
            max_distance_m=max_distance_m,
            edge_subset=edge_subset,
        )


def _reach_worker_count(max_workers: int | None, task_count: int) -> int:
    """How many processes to spread tiles over.

    Deliberately not every core: this runs inside the apply worker, alongside
    DuckDB's own thread pool, and each process holds its own copy of the edge
    arrays plus its tile's pairs. Half the cores, capped, leaves the machine
    able to do anything else — the London worker died of memory exhaustion, so
    the last thing this should do is multiply the peak by the core count.
    """
    import os

    if max_workers is not None:
        return max(1, min(max_workers, task_count))
    if task_count < 2:
        return 1
    cores = os.cpu_count() or 1
    return max(1, min(_REACH_MAX_WORKERS, cores // 2, task_count))


_REACH_MAX_WORKERS = 6

_REACH_WORKER_STATE: dict[str, Any] = {}


def _reach_worker_init(
    edges: tuple[Any, Any, Any], n_nodes: int, max_distance_m: float
) -> None:
    """Hand each process the edge arrays once, not once per tile."""
    _REACH_WORKER_STATE["edges"] = edges
    _REACH_WORKER_STATE["n_nodes"] = n_nodes
    _REACH_WORKER_STATE["max_distance_m"] = max_distance_m


def _reach_worker_tile(task: tuple[Any, Any, Any]) -> list[tuple[Any, Any]]:
    keep, block, edge_subset = task
    return _local_tile_pairs(
        _REACH_WORKER_STATE["edges"],
        keep=keep,
        block=block,
        n_nodes=_REACH_WORKER_STATE["n_nodes"],
        max_distance_m=_REACH_WORKER_STATE["max_distance_m"],
        edge_subset=edge_subset,
    )


_CUTOFF_VISITOR_CLS: Any = None


def _cutoff_visitor_cls() -> Any:
    """The bounded-search visitor class, built once and reused.

    Defining it inside ``_bounded_dijkstra_distances`` rebuilt the class on every
    call, and a density indicator makes ~5 000 of them per run. Cached behind a
    function rather than defined at module scope because ``DijkstraVisitor`` is
    needed at class-definition time, and this module keeps its heavy imports
    inside the functions that use them (see the module docstring).
    """
    global _CUTOFF_VISITOR_CLS
    if _CUTOFF_VISITOR_CLS is None:
        from rustworkx.visit import DijkstraVisitor, PruneSearch

        class _CutoffVisitor(DijkstraVisitor):
            def __init__(self, cutoff: float) -> None:
                self.cutoff = cutoff
                self.distances: dict[int, float] = {}

            def discover_vertex(self, v: int, distance: float) -> None:
                if distance > self.cutoff:
                    raise PruneSearch
                # The int()/float() coercions are deliberate: they pin the key
                # and value types the callers' dicts and sets are built on, and
                # they cost nothing measurable next to the callback itself.
                self.distances[int(v)] = float(distance)

        _CUTOFF_VISITOR_CLS = _CutoffVisitor
    return _CUTOFF_VISITOR_CLS


def _bounded_dijkstra_distances(
    rx_graph: Any, sources: list[int], cutoff: float
) -> dict[int, float]:
    """Bounded multi-source Dijkstra: ``{node_idx: distance}`` for every node
    discovered at distance <= ``cutoff``. Vertices beyond the cutoff raise
    ``PruneSearch`` so the search ends naturally.

    The search runs in Rust but calls back into Python once per discovered
    vertex and once per edge relaxation, so the wrapper — not the algorithm — is
    what this costs. Two things follow: the visitor class is built once
    (``_cutoff_visitor_cls``) rather than per call, and the edge cost is the
    ``float`` builtin rather than ``lambda w: float(w)``, which drops a Python
    frame per relaxation. Measured on the real Las-Palmas-scale network, 5 029
    searches over ~200 nodes each: 809ms -> 685ms (1.18x), byte-identical output
    on every call.

    The cutoff is load-bearing, not a convenience: replacing the visitor with
    rustworkx's native ``dijkstra_shortest_path_lengths`` removes the per-vertex
    callback but explores the whole component, and measured 9x SLOWER.
    """
    import rustworkx as rx

    visitor = _cutoff_visitor_cls()(cutoff)
    rx.dijkstra_search(rx_graph, sources, float, visitor)
    distances: dict[int, float] = visitor.distances
    return distances


def _reproject(geom: BaseGeometry, *, src_crs: str, dst_crs: str) -> Any:
    """Reproject a shapely geometry (cached Transformer per CRS pair; no-op when
    the CRSes match) — the single shared impl in ``ghsci.spatial.geo``."""
    from ghsci.spatial.geo import reproject

    return reproject(geom, src_crs=src_crs, dst_crs=dst_crs)


__all__ = [
    "_DestSnap",
    "_EdgeIndex",
    "_SPEndpoints",
    "_batch_nearest_distance",
    "_bounded_dijkstra_distances",
    "_build_edge_index",
    "_build_edge_index_tables",
    "_build_rx_network",
    "_build_rx_network_tables",
    "_edge_length",
    "_interpolate_density",
    "_interpolate_distance",
    "_points_near_network",
    "_reachable_nodes",
    "_reachable_nodes_batch",
    "_reproject",
    "_snap_points_to_edges",
    "_snap_points_to_nodes",
]
