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
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import shapely.geometry
from shapely.geometry.base import BaseGeometry

from ghsci._abort import raise_if_aborted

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

    Builds straight from the tables, with no intermediate OSMnx/NetworkX
    object: the graph-shaped builder this replaced duplicated every node and
    directed edge into Python dictionaries before folding them into the
    undirected rustworkx graph anyway.
    """
    import numpy as np
    import rustworkx as rx
    from scipy.spatial import KDTree

    # ``attrs={}`` rather than the default ``None``: a rustworkx ``copy()``
    # shares the attrs dict by reference, so the routing CSR cached there
    # (``_reach_csr_arrays``) is built once per network and reused by every
    # producer's copy instead of once per copy.
    rx_graph = (
        rx.PyGraph(multigraph=False, attrs={})
        if bidirectional
        else rx.PyDiGraph(multigraph=False, attrs={})
    )
    # Array operations over the tables, not a Python loop over their rows: on
    # London (617k nodes, 1.69M edge rows) the row loop took 4.2 s and this
    # 0.6 s, for the identical graph (same edges, order and weights).
    node_ids = tables.nodes["osmid"].tolist()
    coords_arr = tables.nodes[["x", "y"]].to_numpy(dtype=float).reshape(-1, 2)
    rx_graph.add_nodes_from([{"osmnx_id": node_id} for node_id in node_ids])
    # A dict built row by row, as before: a repeated id keeps its first place
    # in the mapping and its last row's index.
    nid_to_idx: dict[Any, int] = dict(zip(node_ids, range(len(node_ids)), strict=True))

    ui = _lookup_positions(nid_to_idx, tables.edges["u"])
    vi = _lookup_positions(nid_to_idx, tables.edges["v"])
    lengths = _routing_lengths(tables.edges["length"])
    kept = np.flatnonzero((ui >= 0) & (vi >= 0) & (ui != vi))
    ui, vi, lengths = ui[kept], vi[kept], lengths[kept]
    for i in np.flatnonzero(lengths == 0.0):
        # The straight-line fallback, with the same math.hypot the loop used.
        (ux, uy), (vx, vy) = coords_arr[ui[i]], coords_arr[vi[i]]
        lengths[i] = math.hypot(ux - vx, uy - vy)
    tails, heads = (
        (np.minimum(ui, vi), np.maximum(ui, vi)) if bidirectional else (ui, vi)
    )
    starts, order = _groups_in_table_order(tails * max(len(node_ids), 1) + heads)
    grouped = lengths[order]
    # Parallel edges fold to the shortest, with the loop's order semantics: a
    # NaN length seen first sticks, a NaN seen later never replaces a number.
    folded = np.where(
        np.isnan(grouped[starts]), np.nan, np.fmin.reduceat(grouped, starts)
    )
    first_rows = order[starts]
    emit = np.argsort(first_rows, kind="stable")
    rx_graph.add_edges_from(
        list(
            zip(
                tails[first_rows][emit].tolist(),
                heads[first_rows][emit].tolist(),
                folded[emit].tolist(),
                strict=True,
            )
        )
    )

    kdtree = KDTree(coords_arr) if len(coords_arr) > 0 else None
    return rx_graph, kdtree, nid_to_idx


def _lookup_positions(mapping: dict[Any, int], values: Any) -> Any:
    """``mapping[value]`` for every value, ``-1`` where it is absent."""
    import numpy as np
    import pandas as pd

    if not mapping:
        return np.full(len(values), -1, dtype=np.int64)
    found = pd.Index(list(mapping)).get_indexer(values)
    positions = np.fromiter(mapping.values(), dtype=np.int64, count=len(mapping))
    return np.where(found >= 0, positions[found], -1)


def _routing_lengths(column: Any) -> Any:
    """Each edge row's routing length as ``float(length or 0.0)`` would read it:
    a missing length is 0.0 (and then falls back to a straight line), while a
    NaN length is kept as NaN."""
    import numpy as np

    if column.dtype == object:
        return np.array([float(value or 0.0) for value in column], dtype=float)
    return column.to_numpy(dtype=float, copy=True)


def _groups_in_table_order(keys: Any) -> tuple[Any, Any]:
    """``(starts, order)``: ``order`` sorts rows by key, keeping table order
    within a key, and ``starts`` marks where each key's run begins in it."""
    import numpy as np

    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]
    starts = np.flatnonzero(
        np.concatenate([[True], sorted_keys[1:] != sorted_keys[:-1]])
    )
    return starts, order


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


def _build_edge_index_tables(
    tables: Any,
    nid_to_idx: dict[Any, int],
    *,
    bidirectional: bool = True,
    self_loops: bool = False,
) -> _EdgeIndex:
    """Build the destination-snap STRtree directly from network tables.

    With ``bidirectional=False`` the index is grouped by the UNORDERED node
    pair rather than per table row, and each entry records which way it may be
    travelled. Grouping is what makes a two-way street correct: it is two rows
    (u→v and v→u) whose geometries coincide, so a per-row index would let the
    STRtree pick either arc and then snap a destination as if only that arc's
    direction existed. One entry with two flags cannot lose the other way.

    A street that starts and ends at one node (``u == v``) is left out unless
    ``self_loops`` (the methodology's ``snap_to_self_loops``): it joins nothing, but a
    destination can be nearest to it, and legacy snaps onto it."""
    import numpy as np
    import shapely

    # Array operations over the tables, not a Python loop over their rows: on
    # London's 1.69M edge rows the row loop took 14.0 s and this 0.8 s, for
    # identical geometries, endpoints, lengths and scales.
    node_ids = tables.nodes["osmid"].tolist()
    node_xy = tables.nodes[["x", "y"]].to_numpy(dtype=float).reshape(-1, 2)
    # Coordinates are looked up by id as the loop's {id: xy} dict did: the last
    # row of a repeated id wins.
    last_row = dict(zip(node_ids, range(len(node_ids)), strict=True))
    edges = tables.edges
    u_row = _lookup_positions(last_row, edges["u"])
    v_row = _lookup_positions(last_row, edges["v"])
    tails = _lookup_positions(nid_to_idx, edges["u"])
    heads = _lookup_positions(nid_to_idx, edges["v"])
    kept = np.flatnonzero(
        (tails >= 0)
        & (heads >= 0)
        & ((tails != heads) | self_loops)
        & (u_row >= 0)
        & (v_row >= 0)
    )
    tails, heads = tails[kept], heads[kept]
    u_xy, v_xy = node_xy[u_row[kept]], node_xy[v_row[kept]]
    routing_lengths = _routing_lengths(edges["length"])[kept]
    geoms = np.asarray(edges["geometry"].to_numpy(), dtype=object)[kept]
    straight = (shapely.get_type_id(geoms) != 1) | (shapely.length(geoms) == 0)
    if straight.any():
        geoms[straight] = shapely.linestrings(
            np.stack([u_xy[straight], v_xy[straight]], axis=1)
        )
    first = shapely.get_coordinates(shapely.get_point(geoms, 0))
    # Orient each entry from the endpoint its geometry starts at. Squared
    # distances settle every clear case; a near-tie is decided with the
    # math.dist comparison the loop made, so a tie breaks the same way.
    to_u = ((first - u_xy) ** 2).sum(axis=1)
    to_v = ((first - v_xy) ** 2).sum(axis=1)
    swap = to_u > to_v
    for i in np.flatnonzero(np.abs(to_u - to_v) <= 1e-9 * np.fmax(to_u, to_v)):
        swap[i] = math.dist(first[i], u_xy[i]) > math.dist(first[i], v_xy[i])
    n1 = np.where(swap, heads, tails)
    n2 = np.where(swap, tails, heads)
    planar = shapely.length(geoms)
    scales = np.where(
        (routing_lengths > 0.0) & (planar > 0.0),
        routing_lengths / np.where(planar > 0.0, planar, 1.0),
        1.0,
    )
    forward_ok: list[bool] = []
    backward_ok: list[bool] = []
    if not bidirectional:
        # Directed: one entry per unordered pair, carrying both legalities.
        # Legality is expressed against the STORED entry's orientation, never
        # against the row's own: a two-way street's second row carries the
        # mirrored geometry, so reading its direction from its own coordinates
        # marks the same way legal twice and leaves the other way forbidden —
        # a two-way street silently becomes one-way. The stored entry is the
        # pair's first row; an arc is forward when its tail is that entry's n1.
        pair = np.minimum(n1, n2) * max(len(node_ids), 1) + np.maximum(n1, n2)
        starts, order = _groups_in_table_order(pair)
        group = np.empty(len(pair), dtype=np.int64)
        run_starts = np.zeros(len(pair), dtype=bool)
        run_starts[starts] = True
        group[order] = np.cumsum(run_starts) - 1
        first_rows = order[starts]
        forward = np.bincount(
            group, weights=tails == n1[first_rows][group], minlength=len(starts)
        )
        backward = np.bincount(
            group, weights=tails != n1[first_rows][group], minlength=len(starts)
        )
        emit = np.argsort(first_rows, kind="stable")
        forward_ok = (forward[emit] > 0).tolist()
        backward_ok = (backward[emit] > 0).tolist()
        rows = first_rows[emit]
        geoms, n1, n2, planar, scales = (
            geoms[rows],
            n1[rows],
            n2[rows],
            planar[rows],
            scales[rows],
        )
    geom_list = geoms.tolist()
    # The endpoint tuples hold the int objects already in ``nid_to_idx``, as the
    # loop's did: fresh ints from ``tolist`` held 3.4M objects (+103 MiB on
    # London) for the whole phase.
    shared_ints = {index: index for index in nid_to_idx.values()}
    endpoints = list(
        zip(
            map(shared_ints.__getitem__, n1.tolist()),
            map(shared_ints.__getitem__, n2.tolist()),
            strict=True,
        )
    )
    return _EdgeIndex(
        tree=shapely.STRtree(geom_list) if geom_list else None,
        geoms=geom_list,
        endpoints=endpoints,
        lengths=planar.tolist(),
        scales=scales.tolist(),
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
    # One GEOS call per operation over the whole batch, the same operations
    # the per-destination loop made, so every offset is bit-identical. Open
    # spaces expand to ~178k London entry points, where the loop cost 1.4 s.
    # ``fmax`` mirrors the builtin ``max(0.0, x)``, including for a NaN ``x``.
    targets = np.asarray(points, dtype=object)
    edges = np.asarray(edge_index.geoms, dtype=object)[nearest]
    alongs = np.fmax(0.0, shapely.line_locate_point(edges, targets))
    far_offsets = np.fmax(0.0, np.asarray(edge_index.lengths)[nearest] - alongs)
    connectors = (
        shapely.distance(targets, shapely.line_interpolate_point(edges, alongs))
        if charge or cap is not None
        else np.zeros(len(targets))
    )
    snaps: list[_DestSnap | None] = []
    for i, along, n2_off, connector in zip(
        nearest.tolist(),
        alongs.tolist(),
        far_offsets.tolist(),
        connectors.tolist(),
        strict=True,
    ):
        n1, n2 = edge_index.endpoints[i]
        n1_off = along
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
    # The same three GEOS operations the per-origin loop made (project,
    # interpolate, distance), each issued once over the whole batch, so every
    # offset is bit-identical: 160,824 London origins went from 0.96 s to
    # 0.22 s. ``fmax`` mirrors the builtin ``max(0.0, x)`` it replaces,
    # including for a NaN ``x``.
    origins = np.asarray(points, dtype=object)
    edges = np.asarray(edge_index.geoms, dtype=object)[nearest]
    along = np.fmax(0.0, shapely.line_locate_point(edges, origins))
    connectors = shapely.distance(origins, shapely.line_interpolate_point(edges, along))
    n1_offsets = along
    n2_offsets = np.fmax(0.0, np.asarray(edge_index.lengths)[nearest] - along)
    if scale_units:
        scales = np.array([_edge_scale(edge_index, int(i)) for i in nearest])
        n1_offsets = n1_offsets * scales
        n2_offsets = n2_offsets * scales
    locations: list[NetworkLocation] = []
    for edge_position, n1_off, n2_off, connector in zip(
        nearest.tolist(),
        n1_offsets.tolist(),
        n2_offsets.tolist(),
        connectors.tolist(),
        strict=True,
    ):
        n1, n2 = edge_index.endpoints[edge_position]
        # Mirror of the destination rule, from the other end: LEAVING the
        # projection toward n1 travels the n2→n1 way, toward n2 the n1→n2 way.
        forward_ok, backward_ok = _edge_traversal(edge_index, edge_position)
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
    node_distances: Mapping[int, float],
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


def _interpolate_density(
    endpoints: _SPEndpoints, node_value: dict[int, tuple[float, float]]
) -> tuple[float, float] | None:
    """Legacy two-node density interpolation (``setup_sp.process_distant_nodes``):
    a coincident endpoint (offset 0) uses that node's per-node density directly;
    otherwise the proximity-weighted mean of the two endpoints, weight
    ``wᵢ = 1 − offsetᵢ/(offset1+offset2)`` (the nearer node dominates; weights sum
    to 1). Per field, an endpoint whose density is NaN (unknown) gives way to the
    other one; legacy's grouped ``sum`` would keep only the known endpoint's
    weighted share, understating it. ``None`` when neither endpoint has a per-node
    density (so the caller can fall back to the nearest-node snap)."""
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

        def mix(a: float, b: float) -> float:
            if math.isnan(a):
                return b
            if math.isnan(b):
                return a
            return a * w1 + b * w2

        return (mix(v1[0], v2[0]), mix(v1[1], v2[1]))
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
    """``{node: distance}`` for every node within reach of a destination: the
    mapping form of :func:`nearest_destination_distances`, for callers that look
    nodes up one at a time."""
    return reached_distances(
        nearest_destination_distances(
            rx_graph=rx_graph,
            edge_index=edge_index,
            destinations=destinations,
            max_distance_m=max_distance_m,
            policy=policy,
            stats=stats,
        )
    )


def reached_distances(distances: Any) -> dict[int, float]:
    """``{node: distance}`` for the finite entries of a per-node distance array."""
    import numpy as np

    reached = np.flatnonzero(np.isfinite(distances))
    return dict(zip(reached.tolist(), distances[reached].tolist(), strict=True))


def nearest_destination_distances(
    *,
    rx_graph: Any,
    edge_index: _EdgeIndex,
    destinations: list[shapely.geometry.Point],
    max_distance_m: float,
    policy: Any = None,
    stats: dict[str, int] | None = None,
) -> Any:
    """Multi-source Dijkstra to the nearest destination, **charging the last leg**.

    Returns a float64 array over the graph's nodes: the distance to the nearest
    destination, ``inf`` where none is within ``max_distance_m``. A dense array
    is 5 MB on London's 617k nodes, against ~60 MB for the same distances as a
    dict of boxed floats — which matters once a run keeps one per category.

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

    Offsets are folded with MIN per node, so the super-source carries exactly one arc
    per seeded node: two destinations seeding the same node reach it at the nearer one's
    offset.

    ``max_distance_m`` now bounds ``offset + network_distance``, whereas legacy bounds
    ``pgr_drivingDistance`` on the network distance ALONE and adds the offset afterwards —
    so v2's effective reach from a destination is ``max_distance_m − offset``. Score-neutral
    for any ``max_distance_m >= threshold_m`` (shipped: 1500 vs 500): everything v2 prunes
    had a legacy value ``> max_distance_m >= threshold_m``, which scores 0 either way, as
    does the NULL. It is observable only in raw ``sp_distance_*_m`` values inside the band
    ``(max_distance_m, max_distance_m + offset]``, which no rollup consumes.

    A methodology with ``destination_leg_cap_m`` (``legacy_v4_16``) takes legacy's model
    instead, exactly (``_leg_capped_distances``): the cap bounds the network leg alone,
    the offset is a whole number added after it, and every node's distance is rounded to
    whole metres.

    The search is ``scipy.sparse.csgraph.dijkstra`` from a virtual super-source
    appended to the routing CSR as one extra row, never a mutation of
    ``rx_graph``. It replaced a rustworkx ``dijkstra_search`` that called back
    into a Python visitor for every settled node: on London the five
    destination categories took 0.5-12.7 s each that way and 0.08-0.10 s here,
    with identical reached sets and distances. ``limit`` is inclusive, as the
    visitor's ``distance > cutoff`` pruning was.

    ``policy`` (a ``MethodologyPolicy``) governs how destinations snap — see
    ``_snap_points_to_edges``; destinations it rejects (connector beyond
    ``max_snap_m``) are counted into ``stats["unsnapped_destinations"]`` when a
    dict is supplied, so the caller can put the count into lineage."""

    snapped = _snap_points_to_edges(edge_index, destinations, policy)
    snaps = [snap for snap in snapped if snap is not None]
    if stats is not None:
        stats["unsnapped_destinations"] = len(snapped) - len(snaps)
    return distances_from_snaps(rx_graph, snaps, max_distance_m, policy)


def distances_from_snaps(
    rx_graph: Any, snaps: list[_DestSnap], max_distance_m: float, policy: Any = None
) -> Any:
    """The nearest-destination field from destinations already snapped to the
    network (the search half of :func:`nearest_destination_distances`; also the seam
    the legacy kernel harness feeds legacy's own snaps through).

    Seeds are folded in the graph's own numbering; the search runs on the routing
    layout (``_reach_layout``) and the field is read back in the graph's numbering,
    so nothing outside the search sees the layout."""
    import numpy as np

    node_count = rx_graph.num_nodes()
    if not snaps:
        return np.full(node_count, np.inf)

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

    leg_cap = getattr(policy, "destination_leg_cap_m", None)
    if leg_cap is not None:
        return _leg_capped_distances(rx_graph, seed_offsets, node_count, leg_cap)

    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra

    # A destination-seeded search answers "how far is a destination FROM each
    # node" — which on a directed graph is the wrong question: the journey runs
    # origin → destination. Searching the TRANSPOSE from the same seeds answers
    # the right one, because a path on the transpose is its original reversed.
    # For the symmetric pedestrian graph the two coincide, so nothing changes.
    layout = _reach_layout(rx_graph, reverse=is_directed_graph(rx_graph))
    seed_nodes = np.fromiter(seed_offsets, dtype=np.int32, count=len(seed_offsets))
    seed_costs = np.fromiter(
        seed_offsets.values(), dtype=np.float64, count=len(seed_offsets)
    )
    if layout is None:
        indptr = np.zeros(node_count + 1, dtype=np.int32)
        indices = np.empty(0, dtype=np.int32)
        weights = np.empty(0, dtype=np.float64)
    else:
        indptr, indices, weights = layout.indptr, layout.indices, layout.weights
        seed_nodes = layout.rank[seed_nodes]
    super_source = node_count
    graph = csr_matrix(
        (
            np.concatenate([weights, seed_costs]),
            np.concatenate([indices, seed_nodes]),
            np.append(indptr, indptr[-1] + seed_nodes.size),
        ),
        shape=(node_count + 1, node_count + 1),
    )
    distances = dijkstra(
        graph, directed=True, indices=super_source, limit=max_distance_m
    )[:node_count]
    if layout is not None:
        distances = distances[layout.rank]  # back to the graph's own numbering
    distances.setflags(write=False)
    return distances


def _leg_capped_distances(
    rx_graph: Any,
    seed_offsets: Mapping[int, float],
    node_count: int,
    cap_m: float,
    *,
    max_workers: int | None = None,
) -> Any:
    """Legacy's nearest-destination distances at every node
    (``setup_sp._nearest_poi_distances_from_graph``, whole metres).

    ``min over seeds s with network_distance(s -> v) <= cap of
    (rint(offset_s) + network_distance(s -> v))``, then rounded half to even: the cap
    bounds the walk along the NETWORK from the seed, inclusive, and the offset is added
    after. That is not what one search from a super-source computes (it bounds the
    total, so a seed whose leg is over the cap can still win), so each seed is searched
    on its own, in chunks. ``inf`` where no seed is within the cap.

    Each search is ``_leg_cap_kernel.leg_capped_min_chunk``: a Dijkstra bounded at
    the cap that folds ``rint(offset) + distance`` into each node it settles, so a
    seed costs the nodes within the cap, not the whole graph. The scipy search it
    replaced (``_leg_capped_distances_scipy``, kept as its oracle) wrote a dense row
    over every node per seed: 4,000 seeds on a 608k-node graph took 33.7 s there
    and 0.12 s here, with the same bits. A minimum does not depend on the order it
    is taken in, so the chunks run on threads like the density search's, and the
    result does not depend on how many.

    With no edge, or a cap or offset no methodology has (a negative or NaN cap, an
    offset that is not finite), the scipy search runs instead, so the result is
    still scipy's. A negative street length is refused: no network has one."""
    import numpy as np

    from ghsci.indicators.builtins._leg_cap_kernel import leg_capped_min_chunk

    layout = _reach_layout(rx_graph, reverse=is_directed_graph(rx_graph))
    seeds = np.fromiter(seed_offsets, dtype=np.int32, count=len(seed_offsets))
    offsets = np.rint(
        np.fromiter(seed_offsets.values(), dtype=np.float64, count=len(seed_offsets))
    )
    if layout is None or not cap_m >= 0 or not bool(np.isfinite(offsets).all()):
        return _leg_capped_distances_scipy(rx_graph, seed_offsets, node_count, cap_m)
    csr = (layout.indptr, layout.indices, layout.weights)
    if bool(np.any(layout.weights < 0)):
        # The kernel would loop or overrun its heap; scipy's search hangs or
        # aborts the process on one too.
        raise ValueError("a street of negative length cannot be searched")
    kernel: Any = leg_capped_min_chunk  # numba's stub hides the signature
    # Seeds in the layout's order, as the scipy search takes them. The minimum
    # does not depend on it; neighbouring seeds searched in turn reuse what is in
    # cache.
    seeds = layout.rank[seeds]
    order = np.argsort(seeds)
    seeds, offsets = seeds[order], offsets[order]
    cap = float(cap_m)
    out = np.full(node_count, np.inf)
    chunks = [
        slice(start, start + _REACH_CHUNK_SOURCES)
        for start in range(0, seeds.size, _REACH_CHUNK_SOURCES)
    ]
    workers = _reach_worker_count(max_workers, seeds.size)
    if workers == 1:
        for chunk in chunks:
            raise_if_aborted()
            kernel(*csr, seeds[chunk], offsets[chunk], cap, out)
        return _read_only(np.rint(out[layout.rank]))

    def search(chunk: slice) -> Any:
        # Its own field per chunk: two threads never write one array.
        field = np.full(node_count, np.inf)
        kernel(*csr, seeds[chunk], offsets[chunk], cap, field)
        return field

    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(workers, thread_name_prefix="leg-cap-search")
    try:
        # One cancellation check per finished chunk, as in reached_cell_means.
        for field in pool.map(search, chunks):
            raise_if_aborted()
            np.minimum(out, field, out=out)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return _read_only(np.rint(out[layout.rank]))


def _leg_capped_distances_scipy(
    rx_graph: Any, seed_offsets: Mapping[int, float], node_count: int, cap_m: float
) -> Any:
    """``_leg_capped_distances`` with scipy's Dijkstra, a dense row over every node
    per seed: its oracle in the tests, and what it falls back to for a graph with
    no edge or a cap or offset outside the kernel's domain. Like the kernel, it
    searches the routing layout and maps the field back."""
    import numpy as np
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra

    out = np.full(node_count, np.inf)
    seeds = np.fromiter(seed_offsets, dtype=np.int64, count=len(seed_offsets))
    offsets = np.rint(
        np.fromiter(seed_offsets.values(), dtype=np.float64, count=len(seed_offsets))
    )
    layout = _reach_layout(rx_graph, reverse=is_directed_graph(rx_graph))
    if layout is None:
        # No edge: a seed reaches only itself, at distance 0.
        np.minimum.at(out, seeds, offsets)
        return _read_only(np.rint(out))
    graph = csr_matrix(
        (layout.weights, layout.indices, layout.indptr),
        shape=(node_count, node_count),
    )
    seeds = layout.rank[seeds]
    order = np.argsort(seeds)
    seeds, offsets = seeds[order], offsets[order]
    # The same chunking as legacy, to bound the dense chunk x nodes matrix.
    chunk = int(max(64, min(4096, 4e7 // max(node_count, 1))))
    for start in range(0, len(seeds), chunk):
        block = dijkstra(
            graph,
            directed=True,
            indices=seeds[start : start + chunk],
            # A 0.5 m exploration guard, as legacy's: a node exactly at the cap is
            # visited, then everything beyond the cap is masked out.
            limit=float(cap_m) + 0.5,
        )
        block[block > cap_m] = np.inf
        block += offsets[start : start + chunk, None]
        np.minimum(out, block.min(axis=0), out=out)
    return _read_only(np.rint(out[layout.rank]))


def _read_only(array: Any) -> Any:
    array.setflags(write=False)  # the field is shared by every producer of a run
    return array


def _reachable_nodes(
    rx_graph: Any, source_node: int, max_distance_m: float
) -> set[int]:
    """Bounded single-source Dijkstra; node indices reachable within
    ``max_distance_m`` (inclusive).

    Kept for one-off lookups. The density pass, which needs one search per
    distinct node (~600k on London), reduces them in ``reached_cell_means``.
    """
    return set(_bounded_dijkstra_distances(rx_graph, [source_node], max_distance_m))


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
#: no per-worker copy of the adjacency.
_REACH_MAX_WORKERS = 6


#: Below this many sources a search runs inline, on the calling thread.
#:
#: Starting six threads costs ~0.5 ms, which is more than the whole search on a
#: small region — and the searches are called once per producer, so that
#: overhead lands dozens of times per run. The threshold is deliberately far
#: above the point where threads start paying: London's density pass runs
#: 622,635 sources.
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
#: alongside the signature that invalidates it. This one caches on the graph
#: object because it is derived from that graph's own edges and is invalidated
#: by a signature taken from them; the destination-snap edge index, which is
#: derived from the network TABLES, is a pure function and is memoized one
#: level up in the run-scoped routing prep instead. The searches are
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


#: Where the routing layout is cached (see ``_reach_layout``), beside the CSR it
#: renumbers and under the same signature.
_REACH_LAYOUT_CACHE_KEY = "_ghsci_reach_layout"


@dataclass(frozen=True)
class _ReachLayout:
    """The routing CSR with its nodes renumbered for the searches.

    ``order[i]`` is the graph node at position ``i`` of the renumbered CSR and
    ``rank[node]`` is that position, so ``rank[order] == arange(n)``. A search
    maps its sources through ``rank``, runs on ``indptr`` / ``indices`` /
    ``weights``, and reads its answer back through ``rank``; nothing outside a
    search ever sees a renumbered index."""

    order: Any
    rank: Any
    indptr: Any
    indices: Any
    weights: Any


def _routing_order(indptr: Any, indices: Any, *, symmetric: bool) -> Any:
    """The node order the searches run in: reverse Cuthill-McKee.

    A graph's indices are its table's row order, which is OSM id order. That
    keeps a street's nodes together but spreads a neighbourhood over the whole
    index range, so a bounded search jumps across the distance array and the
    CSR at every step. Reverse Cuthill-McKee numbers the graph breadth first,
    front by front, which keeps every street within about one front: on a
    608,400-node street grid numbered like OSM ids (streets in random order),
    the density search took 5.6 s and 2.9 s renumbered. It reads the pattern
    only, of the graph made symmetric when it is not ``symmetric``."""
    import numpy as np
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import reverse_cuthill_mckee

    n = indptr.size - 1
    pattern = csr_matrix(
        (np.ones(indices.size, dtype=np.int8), indices, indptr), shape=(n, n)
    )
    return reverse_cuthill_mckee(pattern, symmetric_mode=symmetric).astype(np.int32)


def _renumbered_rows(ptr: Any, order: Any, *columns: Any) -> tuple[Any, list[Any]]:
    """A CSR-shaped structure (``ptr`` and its per-entry ``columns``) with its
    rows taken in ``order``: row ``i`` of the result is row ``order[i]``, its
    entries in their own order."""
    import numpy as np

    counts = np.diff(ptr)[order]
    new_ptr = np.zeros(order.size + 1, dtype=ptr.dtype)
    np.cumsum(counts, out=new_ptr[1:])
    take = np.repeat(ptr[order] - new_ptr[:-1], counts) + np.arange(
        new_ptr[-1], dtype=np.int64
    )
    return new_ptr, [column[take] for column in columns]


def _reach_layout(rx_graph: Any, *, reverse: bool = False) -> _ReachLayout | None:
    """The routing CSR (``_reach_csr_arrays``) renumbered by ``_routing_order``,
    or ``None`` for a graph with no edges. Built once per graph and orientation
    and cached on its attrs, like the CSR.

    Renumbering changes the order a search settles nodes that are equally far,
    and nothing else: a distance is the smallest sum of lengths over the paths,
    added in path order from the source, whichever equal node comes first; a
    bound is inclusive either way; a mean is exactly rounded and a minimum is a
    minimum. Every tie-break that reads a node index (nearest-node snapping, the
    edge index, the first cell of a boundary node) runs outside the searches, in
    the graph's own numbering."""
    import numpy as np

    directed = is_directed_graph(rx_graph)
    signature = (rx_graph.num_nodes(), rx_graph.num_edges(), directed, reverse)
    cache_key = (_REACH_LAYOUT_CACHE_KEY, reverse)
    attrs = getattr(rx_graph, "attrs", None)
    if isinstance(attrs, dict):
        entry = attrs.get(cache_key)
        if entry is not None and entry[0] == signature:
            return entry[1]  # type: ignore[no-any-return]

    csr = _reach_csr_arrays(rx_graph, reverse=reverse)
    if csr is None:
        return None
    indptr, indices, weights = csr
    order = _routing_order(indptr, indices, symmetric=not directed)
    rank = np.empty_like(order)
    rank[order] = np.arange(order.size, dtype=order.dtype)
    new_indptr, (new_indices, new_weights) = _renumbered_rows(
        indptr, order, indices, weights
    )
    layout = _ReachLayout(
        order=order,
        rank=rank,
        indptr=new_indptr,
        indices=rank[new_indices],
        weights=new_weights,
    )
    attrs = getattr(rx_graph, "attrs", None)  # _reach_csr_arrays may have made it
    if isinstance(attrs, dict):
        # The layout replaces the CSR it renumbers: no search reads that one,
        # and it is as large as the layout's own arrays.
        attrs.pop((_REACH_CSR_CACHE_KEY, reverse), None)
        attrs[cache_key] = (signature, layout)
    return layout


#: Sources per kernel call: the unit of work a thread takes, and the
#: granularity at which a cancelled run stops (~0.3 s of London's search).
_REACH_CHUNK_SOURCES = 4_096


def reached_cell_means(
    rx_graph: Any,
    sources: Any,
    *,
    cell_ptr: Any,
    cell_idx: Any,
    values: Any,
    max_distance_m: float,
    max_workers: int | None = None,
) -> Any:
    """For each source, the mean of each column of ``values`` over the
    distinct cells of the nodes it reaches within ``max_distance_m``
    (inclusive), each column over the reached cells that hold a value in it
    (NaN is unknown): a ``(len(sources), columns)`` float64 array, NaN where no
    reached cell holds a value. Node ``n`` lies in cells
    ``cell_idx[cell_ptr[n]:cell_ptr[n + 1]]``.

    The mean is ``math.fsum(terms) / len(terms)``, bit for bit (see
    ``_reach_kernel.fsum_cells``), reduced inside the search, per source.

    The search runs on the routing layout (``_reach_layout``): the node -> cell
    map is renumbered with it and the sources are taken in its order, so
    neighbouring searches touch neighbouring memory. Each row of the result is
    its own source's whatever the order, and the rows come back in the caller's.
    """
    import numpy as np

    from ghsci.indicators.builtins._reach_kernel import reached_cell_means_chunk

    kernel: Any = reached_cell_means_chunk  # numba's stub hides the signature
    source_ids = np.asarray(sources, dtype=np.int32)
    values = np.ascontiguousarray(values, dtype=np.float64)
    out = np.zeros((source_ids.size, values.shape[1]), dtype=np.float64)
    cell_ptr = np.asarray(cell_ptr, dtype=np.int64)
    cell_idx = np.asarray(cell_idx, dtype=np.int32)
    layout = _reach_layout(rx_graph)
    by_rank = None
    if layout is None:
        # No edges: each source reaches only itself (distance 0 <= cutoff).
        csr: tuple[Any, Any, Any] = (
            np.zeros(rx_graph.num_nodes() + 1, dtype=np.int32),
            np.empty(0, dtype=np.int32),
            np.empty(0, dtype=np.float64),
        )
    else:
        csr = (layout.indptr, layout.indices, layout.weights)
        cell_ptr, (cell_idx,) = _renumbered_rows(cell_ptr, layout.order, cell_idx)
        ranked = layout.rank[source_ids]
        by_rank = np.argsort(ranked, kind="stable")
        source_ids = ranked[by_rank]
    arrays = (*csr, cell_ptr, cell_idx, values)
    cutoff = float(max_distance_m)

    def search(chunk: slice) -> None:
        kernel(*arrays, source_ids[chunk], cutoff, out[chunk])

    chunks = [
        slice(start, start + _REACH_CHUNK_SOURCES)
        for start in range(0, source_ids.size, _REACH_CHUNK_SOURCES)
    ]
    workers = _reach_worker_count(max_workers, source_ids.size)
    if workers == 1:
        for chunk in chunks:
            raise_if_aborted()
            search(chunk)
    else:
        from concurrent.futures import ThreadPoolExecutor

        pool = ThreadPoolExecutor(workers, thread_name_prefix="reach-search")
        try:
            # One cancellation check per finished chunk. On abort (or a failed
            # chunk) the queued chunks are dropped; only those already running
            # finish, which bounds the wait to one chunk per thread.
            for _ in pool.map(search, chunks):
                raise_if_aborted()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    if by_rank is None:
        return out
    rows = np.empty_like(out)
    rows[by_rank] = out  # back to the caller's order
    return rows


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
                # Cancellation granularity inside a search (without it an
                # in-flight search pinned a cancelled run — the exact failure
                # _abort.py exists for). Checked at the START of every 1024-discovery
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
    "_build_edge_index_tables",
    "_build_rx_network_tables",
    "_edge_length",
    "_interpolate_density",
    "_points_near_network",
    "_reachable_nodes",
    "_reproject",
    "_snap_points_to_edges",
    "connect_points_to_network",
    "distance_from_network_location",
    "nearest_destination_distances",
    "reached_distances",
]
