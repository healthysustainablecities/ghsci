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
from dataclasses import dataclass, field
from typing import Any

import shapely.geometry
from shapely.geometry.base import BaseGeometry

from ghsci.indicators._abort import raise_if_aborted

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


def _build_rx_network_tables(
    tables: Any, *, bidirectional: bool = True
) -> tuple[Any, Any, dict[Any, int]]:
    """Build routing primitives directly from canonical ``network_v1`` tables.

    ``bidirectional=True`` (pedestrian profiles) folds every edge into an
    unordered pair in an undirected ``PyGraph``: a walk is symmetric, so the
    fold is the model, and parallel edges collapse to the shortest.

    ``bidirectional=False`` (cycling / driving) builds a ``PyDiGraph`` and
    keeps the table's rows AS DIRECTED EDGES. The canonical tables already
    encode direction structurally — a two-way street is two rows, a one-way
    street is one — so the fold is precisely what used to destroy one-way
    restrictions, and refusing to fold is the whole correction. Parallel arcs
    in the SAME direction still collapse to the shortest.

    This is scientifically equivalent to :func:`_build_rx_network` for the
    symmetric case but avoids the intermediate OSMnx/NetworkX object, which
    duplicates every node and directed edge into Python dictionaries before
    they are immediately folded into the undirected rustworkx graph.
    """
    import numpy as np
    import rustworkx as rx
    from scipy.spatial import KDTree

    rx_graph = (
        rx.PyGraph(multigraph=False)
        if bidirectional
        else rx.PyDiGraph(multigraph=False)
    )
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
        key = (min(ui, vi), max(ui, vi)) if bidirectional else (ui, vi)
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
class NetworkLocation:
    """A mode-neutral origin connected to its nearest routable edge.

    ``connector_distance`` is the off-network straight-line leg from the
    analytical origin to the projected edge location.  The two endpoint
    offsets then place that location on the graph without collapsing it to an
    intersection.  Keeping these costs separate makes the connector policy
    explicit and reusable by travel-mode-specific routing policies.
    """

    n1_idx: int
    n2_idx: int
    n1_distance: float
    n2_distance: float
    connector_distance: float
    unconnected: bool = False
    """The connector exceeds the methodology's ``max_snap_m``: the origin has
    no defensible walk onto the network, so it must surface as an explicit
    low-confidence state rather than a distance charged across whatever lies
    between it and the street."""


@dataclass(frozen=True)
class _EdgeIndex:
    """An STRtree over the network's edge GEOMETRIES, plus each edge's endpoint node
    indices and length. Backs the destination edge-snap and the entry-point proximity
    gate. ``tree is None`` when the network has no edges."""

    tree: Any
    geoms: list[Any]
    endpoints: list[tuple[int, int]]
    lengths: list[float]
    forward_ok: list[bool] = field(default_factory=list)
    """Whether traversal n1 → n2 is legal on each edge. Empty (the symmetric
    pedestrian index) reads as legal everywhere."""
    backward_ok: list[bool] = field(default_factory=list)
    """Whether traversal n2 → n1 is legal on each edge."""
    scales: list[float] = field(default_factory=list)
    """Per-edge ``routing_length / planar_length`` — the factor that converts a
    PLANAR along-edge offset (``geom.project``) into the GEODESIC metric the
    edge weights use. Empty (legacy/test indexes) reads as 1.0 everywhere. Only
    consulted when the methodology's ``offset_unit_scaling`` is on; the v0
    path keeps its documented ±3.7 % unit mix bit-for-bit."""


def _edge_scale(edge_index: _EdgeIndex, i: int) -> float:
    return edge_index.scales[i] if i < len(edge_index.scales) else 1.0


def _edge_traversal(edge_index: _EdgeIndex, i: int) -> tuple[bool, bool]:
    """``(n1→n2 legal, n2→n1 legal)`` for edge ``i``; both legal on an index
    built without direction (every pedestrian index, and every legacy one)."""
    if i < len(edge_index.forward_ok) and i < len(edge_index.backward_ok):
        return edge_index.forward_ok[i], edge_index.backward_ok[i]
    return True, True


def _unit_scale(routing_length: float, planar_length: float) -> float:
    """``routing_length / planar_length`` with the degenerate cases pinned to
    1.0: a zero/missing routing length (loop or synthetic edge) or a zero
    planar length has no meaningful ratio, and 1.0 keeps that edge's offsets
    in their planar metric rather than blowing them up or zeroing them."""
    if routing_length > 0.0 and planar_length > 0.0:
        return routing_length / planar_length
    return 1.0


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
    scales: list[float] = []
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
        scales.append(_unit_scale(float(data.get("length") or 0.0), float(geom.length)))
    tree = shapely.STRtree(geoms) if geoms else None
    index = _EdgeIndex(
        tree=tree, geoms=geoms, endpoints=endpoints, lengths=lengths, scales=scales
    )
    graph.graph[_EDGE_INDEX_CACHE_KEY] = index
    return index


def _build_edge_index_tables(
    tables: Any, nid_to_idx: dict[Any, int], *, bidirectional: bool = True
) -> _EdgeIndex:
    """Build the destination-snap STRtree directly from network tables.

    With ``bidirectional=False`` the index is grouped by the UNORDERED node
    pair rather than per table row, and each entry records which way it may be
    travelled. Grouping is what makes a two-way street correct: it is two rows
    (u→v and v→u) whose geometries coincide, so a per-row index would let the
    STRtree pick either arc and then snap a destination as if only that arc's
    direction existed. One entry with two flags cannot lose the other way."""
    import shapely
    from shapely.geometry import LineString

    node_xy = {
        row.osmid: (float(row.x), float(row.y))
        for row in tables.nodes.itertuples(index=False)
    }
    geoms: list[Any] = []
    endpoints: list[tuple[int, int]] = []
    lengths: list[float] = []
    scales: list[float] = []
    forward_ok: list[bool] = []
    backward_ok: list[bool] = []
    pair_position: dict[tuple[int, int], int] = {}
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
        if bidirectional:
            geoms.append(geom)
            endpoints.append((ui, vi))
            lengths.append(float(geom.length))
            scales.append(_unit_scale(float(row.length or 0.0), float(geom.length)))
            continue
        # Directed: one entry per unordered pair, carrying both legalities.
        # Legality is expressed against the STORED entry's orientation, never
        # against the row's own: a two-way street's second row carries the
        # mirrored geometry, so reading its direction from its own coordinates
        # marks the same way legal twice and leaves the other way forbidden —
        # a two-way street silently becomes one-way.
        key = (min(ui, vi), max(ui, vi))
        arc_tail = nid_to_idx.get(row.u)
        position = pair_position.get(key)
        if position is None:
            pair_position[key] = len(geoms)
            geoms.append(geom)
            endpoints.append((ui, vi))
            lengths.append(float(geom.length))
            scales.append(_unit_scale(float(row.length or 0.0), float(geom.length)))
            forward_ok.append(arc_tail == ui)
            backward_ok.append(arc_tail != ui)
            continue
        stored_n1, _stored_n2 = endpoints[position]
        if arc_tail == stored_n1:
            forward_ok[position] = True
        else:
            backward_ok[position] = True
    tree = shapely.STRtree(geoms) if geoms else None
    return _EdgeIndex(
        tree=tree,
        geoms=geoms,
        endpoints=endpoints,
        lengths=lengths,
        scales=scales,
        forward_ok=forward_ok,
        backward_ok=backward_ok,
    )


def _snap_points_to_edges(
    edge_index: _EdgeIndex,
    points: list[shapely.geometry.Point],
    policy: Any = None,
) -> list[_DestSnap | None]:
    """Snap each destination to its nearest network EDGE, returning the edge's two
    endpoint nodes and the along-edge walk from each to the projection point.

    ``legacy_v0`` (``policy`` None or all switches off) is the legacy/pgRouting
    model (``ghsci.add_nearest_node_associations``: ``ST_ClosestPoint`` on the
    nearest edge by ``<->``, offsets via ``ST_LineSubstring``): the perpendicular
    hop from the destination onto the line (legacy's ``match_point_distance``)
    is NOT charged — only the walk ALONG the street — and offsets stay planar
    against geodesic edge weights.

    ``v1`` corrects both: with ``connector_charging`` the perpendicular hop is
    added to BOTH endpoint seeds (a destination costs the same last leg an
    origin does — the journey is symmetric), with ``offset_unit_scaling`` the
    along-edge offsets are converted into the edge-weight metric, and with
    ``max_snap_m`` a destination whose connector exceeds the cap returns
    ``None`` instead of being teleported across water, fences or parcels; the
    caller counts those into lineage."""
    if edge_index.tree is None or not points:
        return []
    import numpy as np

    charge = bool(policy is not None and policy.connector_charging)
    scale_units = bool(policy is not None and policy.offset_unit_scaling)
    cap = policy.max_snap_m if policy is not None else None
    nearest = np.atleast_1d(edge_index.tree.nearest(points))
    snaps: list[_DestSnap | None] = []
    for pt, ei in zip(points, nearest, strict=True):
        i = int(ei)
        geom = edge_index.geoms[i]
        n1, n2 = edge_index.endpoints[i]
        along = max(0.0, float(geom.project(pt)))
        n1_off = along
        n2_off = max(0.0, edge_index.lengths[i] - along)
        connector = 0.0
        if charge or cap is not None:
            connector = float(pt.distance(geom.interpolate(along)))
        if cap is not None and connector > cap:
            snaps.append(None)
            continue
        if scale_units:
            k = _edge_scale(edge_index, i)
            n1_off *= k
            n2_off *= k
        if charge:
            n1_off += connector
            n2_off += connector
        # One-way legality for a MID-EDGE destination. Reaching it from n1
        # means travelling the n1→n2 way; from n2, the n2→n1 way. Seeding an
        # illegal endpoint would let the search arrive against the arrow — the
        # error is bounded by the edge, but an edge can be hundreds of metres
        # against a 500 m threshold. An illegal side is dropped by seeding it
        # at infinity, which the per-node MIN fold then ignores.
        forward_ok, backward_ok = _edge_traversal(edge_index, i)
        snaps.append(
            _DestSnap(
                n1_idx=n1,
                n2_idx=n2,
                n1_distance=n1_off if forward_ok else math.inf,
                n2_distance=n2_off if backward_ok else math.inf,
            )
        )
    return snaps


def connect_points_to_network(
    edge_index: _EdgeIndex,
    points: list[shapely.geometry.Point],
    policy: Any = None,
) -> list[NetworkLocation]:
    """Connect analytical origins to their nearest routable edge.

    An origin connector is part of the journey and is always charged (under
    ``v1`` destinations are charged the same way, so the journey is symmetric).
    With ``offset_unit_scaling`` the along-edge offsets are converted into the
    edge-weight metric; with ``max_snap_m`` an origin whose connector exceeds
    the cap is returned ``unconnected=True`` so the caller can surface an
    explicit low-confidence state instead of a distance charged across
    whatever separates the origin from the street. The result contains no
    feature or population state, so callers can derive origins in memory from
    any stable spatial support.
    """
    if edge_index.tree is None or not points:
        return []
    import numpy as np

    scale_units = bool(policy is not None and policy.offset_unit_scaling)
    cap = policy.max_snap_m if policy is not None else None
    nearest = np.atleast_1d(edge_index.tree.nearest(points))
    locations: list[NetworkLocation] = []
    for point, edge_position in zip(points, nearest, strict=True):
        index = int(edge_position)
        edge = edge_index.geoms[index]
        n1, n2 = edge_index.endpoints[index]
        along = max(0.0, float(edge.project(point)))
        projected = edge.interpolate(along)
        n1_off = along
        n2_off = max(0.0, edge_index.lengths[index] - along)
        if scale_units:
            k = _edge_scale(edge_index, index)
            n1_off *= k
            n2_off *= k
        connector = float(point.distance(projected))
        # Mirror of the destination rule, from the other end: LEAVING the
        # projection toward n1 travels the n2→n1 way, toward n2 the n1→n2 way.
        forward_ok, backward_ok = _edge_traversal(edge_index, index)
        locations.append(
            NetworkLocation(
                n1_idx=n1,
                n2_idx=n2,
                n1_distance=n1_off if backward_ok else math.inf,
                n2_distance=n2_off if forward_ok else math.inf,
                connector_distance=connector,
                unconnected=bool(cap is not None and connector > cap),
            )
        )
    return locations


def distance_from_network_location(
    location: NetworkLocation,
    node_distances: dict[int, float],
) -> float | None:
    """Shortest destination distance from a connected analytical origin."""
    candidates: list[float] = []
    n1_distance = node_distances.get(location.n1_idx)
    if n1_distance is not None and not math.isinf(location.n1_distance):
        candidates.append(n1_distance + location.n1_distance)
    n2_distance = node_distances.get(location.n2_idx)
    if n2_distance is not None and not math.isinf(location.n2_distance):
        candidates.append(n2_distance + location.n2_distance)
    if not candidates:
        return None
    return location.connector_distance + min(candidates)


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
    policy: Any = None,
    stats: dict[str, int] | None = None,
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

    The mutate-then-restore (try/finally) leaves ``rx_graph`` exactly as it was found.

    ``policy`` (a ``MethodologyPolicy``) governs how destinations snap — see
    ``_snap_points_to_edges``; destinations it rejects (connector beyond
    ``max_snap_m``) are counted into ``stats["unsnapped_destinations"]`` when a
    dict is supplied, so the caller can put the count into lineage."""
    snapped = _snap_points_to_edges(edge_index, destinations, policy)
    snaps = [snap for snap in snapped if snap is not None]
    if stats is not None:
        stats["unsnapped_destinations"] = len(snapped) - len(snaps)
    if not snaps:
        return {}

    seed_offsets: dict[int, float] = {}
    for snap in snaps:
        for node_idx, offset in (
            (snap.n1_idx, snap.n1_distance),
            (snap.n2_idx, snap.n2_distance),
        ):
            if math.isinf(offset):
                continue  # illegal approach on a one-way edge
            current = seed_offsets.get(node_idx)
            if current is None or offset < current:
                seed_offsets[node_idx] = offset

    # A destination-seeded search answers "how far is a destination FROM each
    # node" — which on a directed graph is the wrong question: the journey runs
    # origin → destination. Searching the TRANSPOSE from the same seeds answers
    # the right one, because a path on the transpose is its original reversed.
    # For the symmetric pedestrian graph the two coincide, so nothing changes.
    search_graph = _reverse_graph(rx_graph) if is_directed_graph(rx_graph) else rx_graph

    super_idx = search_graph.add_node({"super_source": True})
    super_edge_indices: list[int] = []
    for node_idx, offset in seed_offsets.items():
        super_edge_indices.append(search_graph.add_edge(super_idx, node_idx, offset))
    try:
        distances = _bounded_dijkstra_distances(
            search_graph, [super_idx], max_distance_m
        )
    finally:
        for eidx in super_edge_indices:
            search_graph.remove_edge_from_index(eidx)
        search_graph.remove_node(super_idx)

    distances.pop(super_idx, None)
    return distances


def _reverse_graph(rx_graph: Any) -> Any:
    """The transpose of a directed routing graph, node indices preserved.

    Built per call rather than cached on the graph: each producer already
    routes on its own ``rx_template.copy()``, and an O(E) rebuild is far
    cheaper than reasoning about a mutable cache shared with the super-source
    surgery the caller performs."""
    import rustworkx as rx

    reversed_graph = rx.PyDiGraph(multigraph=False)
    reversed_graph.add_nodes_from([None] * rx_graph.num_nodes())
    reversed_graph.add_edges_from(
        [(v, u, weight) for u, v, weight in rx_graph.weighted_edge_list()]
    )
    return reversed_graph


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


def is_directed_graph(rx_graph: Any) -> bool:
    """Whether the routing graph keeps arc direction.

    rustworkx has no ``is_directed`` on either class, so the type IS the
    predicate: ``PyDiGraph`` for a directed profile, ``PyGraph`` for the
    symmetric pedestrian fold."""
    import rustworkx as rx

    return isinstance(rx_graph, rx.PyDiGraph)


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


#: Worker threads for the bounded searches. The kernel releases the GIL, so
#: these are threads rather than processes: no spawn, no graph serialisation,
#: no per-worker copy of the adjacency. Measured on London (622,635 nodes,
#: 33,018 sources, 1,600 m): the previous process pool returned 1.38x for six
#: processes, while six threads over this kernel return 7.9x against that same
#: six-process baseline.
_REACH_MAX_WORKERS = 6


#: Below this many sources a search runs inline, on the calling thread.
#:
#: Starting six threads and a queue costs ~0.5 ms, which is more than the whole
#: search on a small region — and the searches are called once per producer, so
#: that overhead lands dozens of times per run. Measured across the nine-city
#: sweep: indicator_computation rose 1.4-11.6 s per city against the scipy path
#: it replaced, while data_preparation (a handful of large searches) fell. The
#: threshold is deliberately far above the point where threads start paying:
#: London's density pass runs 622,635 sources.
_REACH_PARALLEL_MIN_SOURCES = 20_000


def _reach_worker_count(max_workers: int | None, task_count: int) -> int:
    """Threads to run, never more than there is work to justify them."""
    import os

    if max_workers is not None:
        return max(1, min(max_workers, task_count))
    if task_count < _REACH_PARALLEL_MIN_SOURCES:
        return 1
    return max(1, min(_REACH_MAX_WORKERS, os.cpu_count() or 1, task_count))


#: Where the per-graph symmetric CSR is cached (see ``_reach_csr_arrays``),
#: alongside the signature that invalidates it. Same idiom as
#: ``_EDGE_INDEX_CACHE_KEY``, and needed for the same reason: the searches are
#: called once per producer, and rebuilding the adjacency each time was 31 ms
#: on a 90k-node graph — invisible next to London's search, most of the wall
#: clock on a small region.
_REACH_CSR_CACHE_KEY = "_ghsci_reach_csr"


def _reach_csr_arrays(
    rx_graph: Any, *, reverse: bool = False
) -> tuple[Any, Any, Any] | None:
    """CSR ``(indptr, indices, weights)``, or ``None`` for no edges.

    Symmetric (both directions materialised) for the undirected pedestrian
    graph. For a DIRECTED graph the arcs are kept as stored, and ``reverse``
    transposes them: a search seeded at DESTINATIONS must run on the transpose,
    or it computes distance FROM each destination instead of TO it — the two
    differ by exactly the one-way restrictions the directed graph exists to
    honour.

    Duplicate entries are collapsed by MINIMUM weight, which is what a shortest
    path means by a parallel edge. ``coo_matrix(...).tocsr()`` sums them
    instead, so a graph holding an edge in both directions would silently get
    every weight doubled — the bug that made an early benchmark of this kernel
    look 5x better than it was, by turning a 1,600 m search into an 800 m one.

    Duplicates are rare, so they are detected rather than assumed: the counting
    pass is O(E) like ``tocsr`` itself, and only a graph that actually carries
    one pays for the sort.
    """
    import numpy as np
    from scipy.sparse import coo_matrix

    directed = is_directed_graph(rx_graph)
    # The cache key carries the orientation: forward and reverse CSRs of the
    # same graph share (num_nodes, num_edges) and would otherwise alias.
    signature = (rx_graph.num_nodes(), rx_graph.num_edges(), directed, reverse)
    cache = (
        rx_graph.attrs if isinstance(getattr(rx_graph, "attrs", None), dict) else None
    )
    cache_key = (_REACH_CSR_CACHE_KEY, reverse)
    if cache is not None:
        entry = cache.get(cache_key)
        if entry is not None and entry[0] == signature:
            return entry[1]  # type: ignore[no-any-return]

    arrays = _reach_edge_arrays(rx_graph)
    if arrays is None:
        return None
    rows, cols, data = arrays
    n_nodes = rx_graph.num_nodes()
    if directed:
        # Arcs as stored — folding them is what discarded one-way restrictions.
        rows_both, cols_both = (cols, rows) if reverse else (rows, cols)
        weights_both = data
    else:
        # Both directions: the pedestrian network is an undirected PyGraph, and
        # ``_reach_edge_arrays`` returns one entry per edge in whichever
        # direction it happened to be stored. Reversing a symmetric graph is a
        # no-op, so ``reverse`` is ignored here by construction.
        rows_both = np.concatenate([rows, cols])
        cols_both = np.concatenate([cols, rows])
        weights_both = np.concatenate([data, data])

    shape = (n_nodes, n_nodes)
    occurrences = coo_matrix(
        (np.ones_like(weights_both), (rows_both, cols_both)), shape=shape
    ).tocsr()
    if occurrences.nnz and occurrences.data.max() > 1.5:
        # A real parallel edge: sort and take the minimum per (row, col).
        key = rows_both.astype(np.int64) * n_nodes + cols_both
        order = np.argsort(key, kind="stable")
        key_sorted = key[order]
        starts = np.flatnonzero(
            np.concatenate([[True], key_sorted[1:] != key_sorted[:-1]])
        )
        unique_key = key_sorted[starts]
        weights_unique = np.minimum.reduceat(weights_both[order], starts)
        indices = (unique_key % n_nodes).astype(np.int32)
        row_of = (unique_key // n_nodes).astype(np.int64)
        indptr = np.zeros(n_nodes + 1, dtype=np.int32)
        indptr[1:] = np.cumsum(np.bincount(row_of, minlength=n_nodes))
        weights = weights_unique.astype(np.float64, copy=False)
    else:
        # No duplicates, so summing cannot double anything and scipy's own
        # O(E) conversion is exact here.
        csr = coo_matrix((weights_both, (rows_both, cols_both)), shape=shape).tocsr()
        indptr = csr.indptr.astype(np.int32, copy=False)
        indices = csr.indices.astype(np.int32, copy=False)
        weights = csr.data.astype(np.float64, copy=False)

    built = (indptr, indices, weights)
    if cache is None and getattr(rx_graph, "attrs", None) is None:
        try:
            rx_graph.attrs = {}
            cache = rx_graph.attrs
        except Exception:  # noqa: BLE001 - caching is an optimisation, never a need
            cache = None
    if isinstance(cache, dict):
        cache[cache_key] = (signature, built)
    return built


def _bounded_dijkstra_kernel() -> Any:
    """The compiled kernel, built once per process.

    Compilation is ~0.3 s cold and ~0.1 s against numba's on-disk cache, paid
    once; each call afterwards is native. Kept behind a function so importing
    this module does not compile anything — a config-only code path should not
    pay for a search it never runs.
    """
    global _BOUNDED_DIJKSTRA
    if _BOUNDED_DIJKSTRA is not None:
        return _BOUNDED_DIJKSTRA
    import numpy as np
    from numba import njit

    @njit(cache=True, nogil=True)
    def _kernel(
        indptr: np.ndarray,
        indices: np.ndarray,
        weights: np.ndarray,
        sources: np.ndarray,
        cutoff: float,
        out_src: np.ndarray,
        out_tgt: np.ndarray,
    ) -> tuple[int, int]:
        """Bounded multi-source Dijkstra writing only the pairs it settles.

        Returns ``(written, sources_done)``. Cost tracks the OUTPUT rather than
        the graph: scipy's ``dijkstra`` returns a dense row over every node per
        source, so a 1.6 km neighbourhood in a 622k-node city paid for the city.

        ``sources_done`` is how the block contract survives a fixed buffer. A
        source that would overflow is rolled back whole and reported unstarted,
        so a source's pairs NEVER span two blocks — which is what lets the
        density pass aggregate per block instead of materialising ~5 billion
        pairs.
        """
        n = indptr.size - 1
        capacity = out_src.size
        dist = np.full(n, np.inf, np.float64)
        touched = np.empty(n, np.int32)
        # One push per directed edge at most: an edge relaxes only when its
        # tail settles, and a node settles once per source.
        heap_d = np.empty(indices.size + 1, np.float64)
        heap_v = np.empty(indices.size + 1, np.int32)
        written = 0
        for si in range(sources.size):
            source = sources[si]
            before = written
            n_touched = 0
            heap_size = 1
            heap_d[0] = 0.0
            heap_v[0] = source
            dist[source] = 0.0
            touched[n_touched] = source
            n_touched += 1
            while heap_size > 0:
                best_d = heap_d[0]
                best_v = heap_v[0]
                heap_size -= 1
                heap_d[0] = heap_d[heap_size]
                heap_v[0] = heap_v[heap_size]
                i = 0
                while True:
                    left = 2 * i + 1
                    right = left + 1
                    smallest = i
                    if left < heap_size and heap_d[left] < heap_d[smallest]:
                        smallest = left
                    if right < heap_size and heap_d[right] < heap_d[smallest]:
                        smallest = right
                    if smallest == i:
                        break
                    heap_d[i], heap_d[smallest] = heap_d[smallest], heap_d[i]
                    heap_v[i], heap_v[smallest] = heap_v[smallest], heap_v[i]
                    i = smallest
                if best_d > dist[best_v]:
                    continue  # stale heap entry (lazy deletion)
                if written < capacity:
                    out_src[written] = source
                    out_tgt[written] = best_v
                written += 1  # counted even past capacity, to size the rollback
                for k in range(indptr[best_v], indptr[best_v + 1]):
                    neighbour = indices[k]
                    relaxed = best_d + weights[k]
                    if relaxed <= cutoff and relaxed < dist[neighbour]:
                        if dist[neighbour] == np.inf:
                            touched[n_touched] = neighbour
                            n_touched += 1
                        dist[neighbour] = relaxed
                        heap_d[heap_size] = relaxed
                        heap_v[heap_size] = neighbour
                        j = heap_size
                        heap_size += 1
                        while j > 0:
                            parent = (j - 1) // 2
                            if heap_d[parent] <= heap_d[j]:
                                break
                            heap_d[parent], heap_d[j] = heap_d[j], heap_d[parent]
                            heap_v[parent], heap_v[j] = heap_v[j], heap_v[parent]
                            j = parent
            for t in range(n_touched):
                dist[touched[t]] = np.inf  # clear only what this source touched
            if written > capacity:
                return before, si
        return written, sources.size

    _BOUNDED_DIJKSTRA = _kernel
    return _kernel


_BOUNDED_DIJKSTRA: Any = None


def _reach_blocks_inline(
    kernel: Any,
    indptr: Any,
    indices: Any,
    weights: Any,
    sources: Any,
    cutoff: float,
    block_entries: int,
) -> Iterator[tuple[Any, Any]]:
    """Blocks for one run of sources, on the calling thread.

    Also the body each worker thread runs, so the two paths cannot drift.
    """
    import numpy as np

    buffer_src = np.empty(block_entries, dtype=np.int32)
    buffer_tgt = np.empty(block_entries, dtype=np.int32)
    position = 0
    while position < sources.size:
        written, advanced = kernel(
            indptr,
            indices,
            weights,
            sources[position:],
            cutoff,
            buffer_src,
            buffer_tgt,
        )
        if advanced == 0:
            raise RuntimeError(
                "a single source reaches more than one block holds "
                f"({block_entries} pairs); raise _REACH_BATCH_ENTRIES or "
                "lower the search radius"
            )
        # Copied out: the buffer is reused by the next call, and the consumer
        # holds the block past that point.
        yield buffer_src[:written].copy(), buffer_tgt[:written].copy()
        position += advanced


def iter_reachable_pair_blocks(
    rx_graph: Any,
    sources: list[int],
    max_distance_m: float,
    *,
    max_workers: int | None = None,
) -> Iterator[tuple[Any, Any]]:
    """Yield ``(source_ids, reached_node_ids)`` int32 arrays, one pair per block.

    The reachable set is never turned into Python objects: the kernel writes the
    pairs columnar, so a consumer that wants to reduce them relationally can
    hand them straight to Arrow.

    **A source's pairs never span two blocks**, and sources within a block are
    emitted in ascending order. The density pass depends on both: it aggregates
    each block to one value per source, which is only exact because a source's
    distinct-cell set is complete within its block.

    Cost tracks the neighbourhood, not the city. scipy's bounded ``dijkstra``
    returns a dense distance row over EVERY node in the graph per source —
    measured with the cutoff and source count held constant, 56 us per source at
    10k nodes and 1,969 us at 624k while the pairs found stayed flat, which is
    why London's density pass (622,635 nodes) once ran ~25 minutes and held
    ~13 GB before the worker was killed.
    """
    if not sources:
        return
    import queue
    import threading
    import time

    import numpy as np

    source_ids = np.asarray(sources, dtype=np.int32)
    csr = _reach_csr_arrays(rx_graph)
    if csr is None:
        # No edges: each source reaches only itself (distance 0 <= cutoff).
        yield source_ids, source_ids
        return
    indptr, indices, weights = csr
    kernel = _bounded_dijkstra_kernel()

    workers = _reach_worker_count(max_workers, len(source_ids))
    n_nodes = indptr.size - 1
    if workers == 1:
        # Inline: the generator IS the search, so a small region pays neither
        # thread startup nor a queue hop. Block granularity is also the
        # cancellation granularity — this loop is the multi-minute path that
        # used to pin a cancelled run until it finished on its own.
        for block in _reach_blocks_inline(
            kernel,
            indptr,
            indices,
            weights,
            source_ids,
            float(max_distance_m),
            min(_REACH_BATCH_ENTRIES, max(1, len(source_ids) * n_nodes)),
        ):
            raise_if_aborted()
            yield block
        return
    slices = [chunk for chunk in np.array_split(source_ids, workers) if chunk.size]
    # A slice cannot emit more than one pair per (source, node), so a small
    # graph gets a small buffer. Allocating the full block for every call cost
    # 6 x 32 MB on graphs that never need it.
    block_entries = min(
        _REACH_BATCH_ENTRIES, max(1, max(chunk.size for chunk in slices) * n_nodes)
    )
    blocks: queue.Queue[Any] = queue.Queue(maxsize=len(slices))
    failures: list[BaseException] = []
    stop = threading.Event()
    _DONE = object()

    def _put(item: Any) -> bool:
        """Bounded put that gives up once the consumer has stopped consuming.

        A plain ``put`` deadlocks on cancellation: the consumer raises out of
        the yield loop, nothing drains the full queue, and every producer
        wedges forever holding its buffers — the exact class of leak the abort
        exists to end."""
        while not stop.is_set():
            try:
                blocks.put(item, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def _search(slice_sources: Any) -> None:
        try:
            for block in _reach_blocks_inline(
                kernel,
                indptr,
                indices,
                weights,
                slice_sources,
                float(max_distance_m),
                block_entries,
            ):
                if not _put(block):
                    return
        except BaseException as exc:  # noqa: BLE001 - re-raised on the consumer
            failures.append(exc)
        finally:
            # A sentinel per thread, so the consumer learns a thread finished
            # from the queue itself. Polling with a timeout instead cost a fixed
            # 50 ms tail on EVERY call. Best-effort under ``stop``: the drain
            # in the consumer's ``finally`` no longer needs the sentinel.
            _put(_DONE)

    threads = [
        threading.Thread(
            target=_search, args=(chunk,), name="reach-search", daemon=True
        )
        for chunk in slices
    ]
    for thread in threads:
        thread.start()

    try:
        remaining = len(threads)
        while remaining:
            # Cancellation check per block: this queue is fed by the
            # multi-minute searches, so the consumer boundary is where a
            # cancelled run actually gets to stop.
            raise_if_aborted()
            block = blocks.get()
            if block is _DONE:
                remaining -= 1
                continue
            yield block
    finally:
        # Normal completion: producers are already done (their sentinels were
        # consumed) and this is a no-op. Abort/error: wake every producer
        # blocked on a full queue so the daemon threads exit instead of
        # wedging with their buffers pinned. Bounded: a producer mid-search
        # can't be interrupted, so past the deadline it is abandoned — ``stop``
        # is set, its next put attempt exits it, and it is a daemon.
        stop.set()
        deadline = time.monotonic() + 5.0
        for thread in threads:
            while thread.is_alive() and time.monotonic() < deadline:
                try:
                    while True:
                        blocks.get_nowait()
                except queue.Empty:
                    pass
                thread.join(timeout=0.2)
    if failures:
        raise failures[0]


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
                self._since_abort_check = 0

            def discover_vertex(self, v: int, distance: float) -> None:
                if distance > self.cutoff:
                    raise PruneSearch
                # Cancellation granularity for the ONE search the grid access
                # kernels run (a metro super-source search discovers hundreds
                # of thousands of vertices; without this an in-flight search
                # pinned a cancelled run — the exact failure _abort.py exists
                # for, which until now only the density block iterators
                # honoured). Checked at the START of every 1024-discovery
                # window — same per-callback cost (one compare + increment),
                # and a cancelled search dies on its next discovery instead of
                # up to 1023 later; IndicatorAbortedError propagates out of
                # rx.dijkstra_search like any visitor exception.
                if self._since_abort_check == 0:
                    raise_if_aborted()
                self._since_abort_check = (self._since_abort_check + 1) % 1024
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
    "NetworkLocation",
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
    "connect_points_to_network",
    "distance_from_network_location",
]
