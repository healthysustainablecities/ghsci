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

import math
from collections.abc import Iterator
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


def _reach_csr(rx_graph: Any) -> Any:
    """The undirected CSR adjacency the bounded searches run over, or ``None``
    when the graph has no edges."""
    import numpy as np
    from scipy.sparse import coo_matrix

    n_nodes = rx_graph.num_nodes()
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
    # Upper triangle only; ``directed=False`` makes scipy read it both ways,
    # matching the undirected PyGraph the pedestrian network is built as.
    return coo_matrix((data, (rows, cols)), shape=(n_nodes, n_nodes)).tocsr()


def iter_reachable_pair_blocks(
    rx_graph: Any, sources: list[int], max_distance_m: float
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
    """
    if not sources:
        return
    import numpy as np
    from scipy.sparse.csgraph import dijkstra as _sp_dijkstra

    source_ids = np.asarray(sources, dtype=np.int32)
    csr = _reach_csr(rx_graph)
    if csr is None:
        # No edges: each source reaches only itself (distance 0 <= cutoff).
        yield source_ids, source_ids
        return
    n_nodes = rx_graph.num_nodes()
    chunk = max(1, min(len(sources), _REACH_BATCH_ENTRIES // max(1, n_nodes)))
    source_array = source_ids
    for start in range(0, len(source_array), chunk):
        block = source_array[start : start + chunk]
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
