"""Accessibility producers — per-sample-point network metrics as scalar
``direct`` indicators.

These indicators replace the former ``AccessibilityLoader`` (a
``@source_loader`` that ran a multi-source rustworkx Dijkstra during the
**ingest apply** and wrote observations). Computing "distance to the nearest
market over the pedestrian network" needs the routable graph + a Dijkstra — it
is a **derived metric**, not an ingested fact — so in GHSCI's paradigm each is
an ``indicator_result``, exactly like the existing ``population_per_sqkm``
(``computation_kind="direct"``, ``FeatureInput`` + ``ObservationInput`` →
scalar numeric result per feature). Reclassifying keeps ingest lightweight
(Explore no longer triggers the ~13-minute Dijkstra) and makes the model more
consistent: facts are observations, computed metrics are indicator results.

Two families live here, all sharing one Dijkstra/graph core:

* **Distance producers** (8): ``sp_distance_<destination>_m`` — per-sample-point
  network distance to the nearest destination of a category. Consumed by the
  Family-1 ``sp_access_<x>_score`` composites (soft-threshold scoring).
* **Density producers** (2): ``sp_local_nh_avg_pop_density`` /
  ``sp_local_nh_avg_intersection_density`` — neighbourhood population +
  intersection density within a network buffer. Consumed by the Family-2-gc
  grid roll-ups and the Family-3 walkability composite.

**Inputs** (resolved by the worker through the project DB — the same machinery
``population_per_sqkm`` uses): ``FeatureInput("network")`` (the sentinel feature
whose ``attributes_json`` points at the GeoParquet nodes+edges), the projected
``FeatureInput("sample_point")`` origins (already in the network's metric CRS —
see the sample_point CRS gotcha in CLAUDE.md), the destination
``FeatureInput(...)`` for the category (EPSG:4326, reprojected here), and for
density ``FeatureInput("grid_cell")`` + ``ObservationInput("population_total")``.

**Per-project params** flow through the indicator-parameter channel
(``resolve_indicator_run_args`` → ``params_by_slug`` → ``worker.run_indicator``):
the generic ``ghsci.indicators.config.indicator_params_by_slug`` overlays
``project_config.indicators.overrides[slug]`` on each indicator's parameter-model
defaults (the indicator analogue of the loaders' ``params_by_role``).

**Routing preparation** reads canonical node/edge tables without constructing
OSMnx/NetworkX. A bounded artifact-content cache shares those tables, then the
run-scoped routing-prep cache shares one rustworkx graph, KDTree, edge
STRtree, and sample-point snap across the ~10 sibling producers, and each
destination category is routed once for all of them
(``nearest_destination_field``). Nothing mutates the shared graph.

**Null metrics**: a sample point with no destination reachable within the search
radius (or a category with zero destinations in the AOI) yields a
``quality_flag="null"`` row. The downstream ``ObservationInput``/
``IndicatorResultInput(projection="values")`` path filters NULLs at the SQL
level, so the soft-threshold scorer naturally lands at "no access" — matching
the legacy loader's null-observation behaviour.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, cast

import shapely.geometry
import shapely.wkb

from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._input_cache import FrozenDict
from ghsci.indicators.builtins._accessibility_config import (
    _CURATED_CRS,
    _DENSITY_PRODUCERS,
    DESTINATION_CATEGORIES,
    SAMPLE_POINT_KEYS,
    DensityProducerParams,
    DistanceProducerParams,
    _DestSpec,
)
from ghsci.indicators.builtins._accessibility_core import (
    _build_edge_index_tables,
    _build_rx_network_tables,
    _EdgeIndex,
    _interpolate_density,
    _points_near_network,
    _reachable_nodes,
    _reproject,
    _SPEndpoints,
    nearest_destination_distances,
    reached_cell_means,
    reached_distances,
)
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.spatial.geo import reproject_many
from ghsci.storage.interfaces.feature import PointFeatures
from ghsci.storage.interfaces.observation import QualityFlag

# ---------------------------------------------------------------------
# Routing-structure build (shared graph + rustworkx PyGraph + KDTree).
# ---------------------------------------------------------------------


def _routing_structures(
    sentinel_feature: Any,
    shared_artifacts: RunScopedArtifactCache | None = None,
) -> tuple[Any, Any, Any, dict[Any, int], _EdgeIndex]:
    """``(tables, rx_graph, kdtree, nid_to_idx, edge_index)`` for the network.

    ``_build_rx_network_tables`` does not return a node-coordinate array — nobody
    consumed it, and ``kdtree.data`` already exposes the same coordinates.

    The KDTree snaps ORIGINS (sample points, which sit on the network); the edge index
    snaps DESTINATIONS to their nearest edge so the walk along the street to the door can
    be charged (see ``nearest_destination_distances``).

    Canonical tables are memoized at artifact-content level. No OSMnx graph or
    NetworkX dictionaries are built. The rustworkx graph, KDTree, and edge
    STRtree are constructed once in the shared routing-prep cache.
    """
    from ghsci.spatial.network_io import (
        load_network_tables_from_feature,
        network_profile_is_bidirectional,
        require_bidirectional_profile,
    )

    attrs = getattr(sentinel_feature, "attributes_json", None) or {}
    require_bidirectional_profile(attrs)
    bidirectional = network_profile_is_bidirectional(attrs)
    tables = load_network_tables_from_feature(sentinel_feature, shared_artifacts)
    rx_graph, kdtree, nid_to_idx = _build_rx_network_tables(
        tables, bidirectional=bidirectional
    )
    edge_index = _build_edge_index_tables(
        tables, nid_to_idx, bidirectional=bidirectional
    )
    return tables, rx_graph, kdtree, nid_to_idx, edge_index


@dataclass(frozen=True)
class _RoutingCtx:
    """The shared inputs every accessibility producer needs: the network
    sentinel + rebuilt routing structures + snapped sample points + CRS.

    The raw ``[(sp_id, Point), …]`` list is deliberately NOT carried: producers consume
    sample points only as ``sp_node_ids`` / ``sp_endpoints`` (already snapped to the
    graph), so holding the un-snapped points too was a field nothing read."""

    sentinel: Any
    network: Any
    rx_graph: Any
    kdtree: Any
    edge_index: _EdgeIndex
    sp_node_ids: list[tuple[Any, int]]
    sp_endpoints: dict[Any, _SPEndpoints]
    net_crs: str
    samples: _SampleArrays


@dataclass(frozen=True)
class _SampleArrays:
    """The snapped sample points as arrays aligned to ``ids``: the snapped
    node, and each point's two edge endpoints (``-1`` where the node is not in
    the graph) with their along-edge offsets. ``has_endpoints`` is False where
    a point carries no endpoint metadata."""

    ids: list[Any]
    node: Any
    n1: Any
    n2: Any
    n1_distance: Any
    n2_distance: Any
    has_endpoints: Any


def _sample_arrays(
    sp_node_ids: Iterable[tuple[Any, int]], sp_endpoints: Mapping[Any, _SPEndpoints]
) -> _SampleArrays:
    import numpy as np

    ids = [sp_id for sp_id, _node in sp_node_ids]
    endpoints = [sp_endpoints.get(sp_id) for sp_id in ids]

    def column(read: Callable[[_SPEndpoints], Any], missing: Any, dtype: Any) -> Any:
        return np.array(
            [missing if e is None else read(e) for e in endpoints], dtype=dtype
        )

    return _SampleArrays(
        ids=ids,
        node=np.array([node for _sp_id, node in sp_node_ids], dtype=np.int64),
        n1=column(lambda e: -1 if e.n1_idx is None else e.n1_idx, -1, np.int64),
        n2=column(lambda e: -1 if e.n2_idx is None else e.n2_idx, -1, np.int64),
        n1_distance=column(lambda e: e.n1_distance, 0.0, np.float64),
        n2_distance=column(lambda e: e.n2_distance, 0.0, np.float64),
        has_endpoints=np.array([e is not None for e in endpoints], dtype=bool),
    )


@dataclass(frozen=True)
class _SharedRoutingPrep:
    """The immutable, expensive prep every routing producer shares: the
    rustworkx routing graph (read-only: searches run on its cached CSR and
    nothing mutates it), the KDTree, the node-id map,
    the edge index, the snapped sample points and their endpoint metadata.
    All fields are read-only by construction (tuples / read-only proxies /
    scipy KDTree, whose queries are thread-safe)."""

    rx_template: Any
    kdtree: Any
    nid_to_idx: Any
    edge_index: _EdgeIndex
    sp_node_ids: tuple[tuple[Any, int], ...]
    sp_endpoints: Any
    net_crs: str
    samples: _SampleArrays


@dataclass(frozen=True)
class SharedNetworkRouting:
    """Mode-specific network primitives shared by every origin support.

    Grid-cell accessibility and pedestrian sampling differ only in how origins
    are located.  They must not rebuild the graph, node index, or edge index.
    """

    rx_template: Any
    kdtree: Any
    nid_to_idx: Any
    edge_index: _EdgeIndex
    net_crs: str


def shared_network_routing(
    sentinel: Any,
    network: Any,
    shared_artifacts: RunScopedArtifactCache | None = None,
    *,
    self_loops: bool = False,
) -> SharedNetworkRouting | None:
    """Build the immutable routing substrate once per network artifact.

    ``self_loops`` puts streets that start and end at one node into the edge index
    (the methodology's ``snap_to_self_loops``)."""

    from ghsci.spatial.network_io import (
        network_profile_is_bidirectional,
        require_bidirectional_profile,
    )

    attrs = getattr(sentinel, "attributes_json", None) or {}
    require_bidirectional_profile(attrs)
    bidirectional = network_profile_is_bidirectional(attrs)

    def compute() -> SharedNetworkRouting | None:
        rx_template, kdtree, nid_to_idx = _build_rx_network_tables(
            network, bidirectional=bidirectional
        )
        if kdtree is None:
            return None
        return SharedNetworkRouting(
            rx_template=rx_template,
            kdtree=kdtree,
            nid_to_idx=FrozenDict(nid_to_idx),
            edge_index=_build_edge_index_tables(
                network,
                nid_to_idx,
                bidirectional=bidirectional,
                self_loops=self_loops,
            ),
            net_crs=_network_crs(network),
        )

    if shared_artifacts is None:
        return compute()
    artifact_sha = str(sentinel.attributes_json.get("artifact_sha256", ""))
    return shared_artifacts.get_or_compute(
        "network_routing",
        (artifact_sha, "self_loops") if self_loops else (artifact_sha,),
        compute,
    )


# ~10 producers per phase repeat a 103k-point WKB decode + KDTree build + snap
# without the run-scoped shared-artifact tier.


def _shared_routing_prep(
    sentinel: Any,
    network: Any,
    sample_points: PointFeatures,
    shared_artifacts: RunScopedArtifactCache | None = None,
    policy: Any = None,
) -> _SharedRoutingPrep | None:
    """Build or reuse the routing prep through the engine's shared tier.

    ``policy`` (``MethodologyPolicy``) decides whether persisted sample-point
    offsets are rescaled into the edge-weight metric; it is part of the cache
    key because the prep is shared across sibling producers."""

    def compute() -> _SharedRoutingPrep | None:
        routing = shared_network_routing(
            sentinel,
            network,
            shared_artifacts,
            self_loops=bool(getattr(policy, "snap_to_self_loops", False)),
        )
        if routing is None:
            return None
        if not len(sample_points):
            return None
        sp_node_ids = tuple(_map_sample_points_to_nodes(routing.kdtree, sample_points))
        sp_endpoints = FrozenDict(
            _load_sample_point_endpoints(
                sample_points,
                routing.nid_to_idx,
                rx_graph=routing.rx_template,
                policy=policy,
            )
        )
        return _SharedRoutingPrep(
            rx_template=routing.rx_template,
            kdtree=routing.kdtree,
            # FrozenDict, not MappingProxyType: shared payloads must stay
            # real dicts for any isinstance(..., dict) consumer while still
            # refusing mutation (see _input_cache.FrozenDict).
            nid_to_idx=routing.nid_to_idx,
            edge_index=routing.edge_index,
            sp_node_ids=sp_node_ids,
            sp_endpoints=sp_endpoints,
            net_crs=routing.net_crs,
            samples=_sample_arrays(sp_node_ids, sp_endpoints),
        )

    if shared_artifacts is None:
        return compute()
    # The resolver freezes and shares this exact input object for the same
    # phase, so its run-local identity is sufficient and avoids rehashing every
    # sample-point row once per sibling producer.
    key = (
        str(sentinel.attributes_json.get("artifact_sha256", "")),
        id(sample_points),
        getattr(policy, "version", None),
    )
    return shared_artifacts.get_or_compute("routing_prep", key, compute)


def _network_crs(network: Any) -> str:
    if hasattr(network, "target_crs"):
        return str(network.target_crs)
    from ghsci.spatial.network_io import network_crs as _net_crs

    return _net_crs(network)


def _prepare_routing(
    inputs: dict[str, Any],
    shared_artifacts: RunScopedArtifactCache | None = None,
    policy: Any = None,
) -> _RoutingCtx | None:
    """Shared kernel prologue for both the distance and density producers:
    locate the ``network`` sentinel and reuse (or build once) the shared
    routing prep. Returns ``None``
    when the sentinel, the network nodes, or the sample points are absent —
    the producer then yields nothing (its result_set is empty-but-succeeded)."""
    from ghsci.performance import task_performance_phase
    from ghsci.spatial.network_io import load_network_tables_from_feature

    with task_performance_phase("kernel.routing_prep"):
        sentinel = next(
            (f for f in inputs["network"] if f.type_slug == "network"), None
        )
        if sentinel is None:
            return None
        network = load_network_tables_from_feature(sentinel, shared_artifacts)
        shared = _shared_routing_prep(
            sentinel,
            network,
            inputs["sample_points"],
            shared_artifacts,
            policy=policy,
        )
        if shared is None:
            return None
        return _RoutingCtx(
            sentinel=sentinel,
            network=network,
            rx_graph=shared.rx_template,
            kdtree=shared.kdtree,
            edge_index=shared.edge_index,
            sp_node_ids=list(shared.sp_node_ids),
            sp_endpoints=shared.sp_endpoints,
            net_crs=shared.net_crs,
            samples=shared.samples,
        )


def _map_sample_points_to_nodes(
    kdtree: Any, sample_points: PointFeatures
) -> list[tuple[Any, int]]:
    """``[(sample_point_id, nearest node), …]`` in the points' order. The points
    are already in the network's metric CRS (per the SamplePointLoader contract
    — see the sample_point CRS gotcha in CLAUDE.md), so they need no
    reprojection before the KDTree snap; the query runs on every core.

    Origins only: a sample point sits ON the network, so its nearest node is
    where it is. A destination is off-network and snaps to the nearest EDGE
    (``_snap_points_to_edges``)."""
    import numpy as np

    if kdtree is None or not len(sample_points):
        return []
    _, nodes = kdtree.query(
        np.column_stack([sample_points.x, sample_points.y]), k=1, workers=-1
    )
    return list(zip(sample_points.ids, np.atleast_1d(nodes).tolist(), strict=True))


def _endpoint_unit_scale(
    rx_graph: Any, n1_idx: int | None, n2_idx: int | None, planar_sum: float
) -> float:
    """``edge_weight / (n1_off + n2_off)`` for a persisted sample point — the
    sum of its two planar offsets IS the planar edge length, and the folded
    graph's weight is that edge's geodesic length (parallel edges fold to the
    shortest, so this is the min-length edge's scale — acceptable, documented).
    Degenerate cases pin to 1.0: loop edges (sampled by the loader, skipped by
    the graph build), an endpoint missing from the graph, no folded edge
    between the two, or a zero offset sum."""
    if rx_graph is None or n1_idx is None or n2_idx is None or n1_idx == n2_idx:
        return 1.0
    if planar_sum <= 0.0:
        return 1.0
    try:
        weight = float(rx_graph.get_edge_data(n1_idx, n2_idx))
    except Exception:  # noqa: BLE001 - rustworkx raises its own NoEdge error
        return 1.0
    return weight / planar_sum if weight > 0.0 else 1.0


def _load_sample_point_endpoints(
    sample_points: PointFeatures,
    nid_to_idx: dict[Any, int],
    rx_graph: Any = None,
    policy: Any = None,
) -> dict[Any, _SPEndpoints]:
    """``{sample_point_id: _SPEndpoints}`` from the ``n1``/``n2``/``*_distance``
    keys SamplePointLoader stores in ``attributes_json`` (street-sample-points
    origin model). Sample points without those keys (e.g. the ``grid`` origin
    model) get no entry — the two-node path falls back to the nearest-node snap
    for them. The stored node ids are strings (``str(osmid)``); ``nid_to_idx`` is
    keyed by the graph's native node id, so we match on string form.

    The persisted offsets are PLANAR metres. Under a methodology with
    ``offset_unit_scaling`` they are rescaled at load into the geodesic
    edge-weight metric (see ``_endpoint_unit_scale``); ``legacy_v0`` keeps them
    as stored, bit-for-bit."""
    idx_by_str = {str(nid): idx for nid, idx in nid_to_idx.items()}
    rescale = bool(policy is not None and policy.offset_unit_scaling)
    attributes = sample_points.attributes
    out: dict[Any, _SPEndpoints] = {}
    for feature_id, n1, n2, n1_text, n2_text in zip(
        sample_points.ids,
        attributes["n1"],
        attributes["n2"],
        attributes["n1_distance"],
        attributes["n2_distance"],
        strict=True,
    ):
        if n1 is None or n2 is None:
            continue
        n1_idx = idx_by_str.get(n1)
        n2_idx = idx_by_str.get(n2)
        n1_off = 0.0 if n1_text is None else float(n1_text)
        n2_off = 0.0 if n2_text is None else float(n2_text)
        if rescale:
            k = _endpoint_unit_scale(rx_graph, n1_idx, n2_idx, n1_off + n2_off)
            n1_off *= k
            n2_off *= k
        out[feature_id] = _SPEndpoints(
            n1_idx=n1_idx,
            n2_idx=n2_idx,
            n1_distance=n1_off,
            n2_distance=n2_off,
        )
    return out


#: Fallbacks for the open-space entry geometry when no policy is supplied
#: (direct kernel use and unit tests). The values themselves — and the reasons
#: they are what they are — live on ``MethodologyPolicy``
#: (``open_space_entry_interval_m`` / ``open_space_network_gate_m``), so a
#: deployment tunes them in one documented place rather than by editing a
#: kernel. Access to a park is access to its EDGE, not its centroid: a
#: centroid/representative-point collapse overstates distances in proportion
#: to park size (measured on Las Palmas: large-park access 0.38x legacy).
_POLYGON_ENTRY_INTERVAL_M = 20.0
_POLYGON_ENTRY_NETWORK_GATE_M = 30.0


def _policy_metres(policy: Any, field: str, fallback: float) -> float:
    """A tunable distance from the policy, or the fallback when unset.

    ``is None``, not ``or``: these are now operator-tunable, and ``0.0`` is a
    meaningful setting rather than an accident. A gate of 0 means "the edge must
    actually touch the boundary" — precisely the strict entrance semantics
    someone would reach for when revisiting the open-space question — and
    ``0.0 or 30.0`` would have silently handed them the published tolerance
    instead, making the experiment look like it changed nothing.
    """
    value = getattr(policy, field, None)
    return fallback if value is None else float(value)


def _entry_interval_m(policy: Any) -> float:
    return _policy_metres(
        policy, "open_space_entry_interval_m", _POLYGON_ENTRY_INTERVAL_M
    )


def _entry_gate_m(policy: Any) -> float:
    return _policy_metres(
        policy, "open_space_network_gate_m", _POLYGON_ENTRY_NETWORK_GATE_M
    )


def _polygon_entry_points(
    geom: Any, interval_m: float = _POLYGON_ENTRY_INTERVAL_M
) -> Iterable[shapely.geometry.Point]:
    """Pseudo entry points every ``interval_m`` along each exterior ring of a
    (Multi)Polygon — the legacy ``aos_nodes`` construction (per-part
    ``ST_ExteriorRing`` + interpolation at fractions ``0, s, 2s, … ≤ 1``;
    interior rings/holes deliberately ignored, as in legacy). The caller's
    multi-source Dijkstra takes the min over all of them, so "distance to the
    park" becomes distance to its nearest boundary point."""
    parts = getattr(geom, "geoms", [geom])
    for part in parts:
        ring = getattr(part, "exterior", None)
        if ring is None or ring.length == 0:
            yield part.representative_point()
            continue
        length = ring.length
        step = interval_m / length
        fraction = 0.0
        while fraction <= 1.0:
            yield ring.interpolate(fraction, normalized=True)
            fraction += step


def _filter_destinations(
    destination_rows: list[Any],
    dest: _DestSpec,
    src_crs: str,
    network_crs: str,
    *,
    edge_index: _EdgeIndex,
    policy: Any = None,
    stats: dict[str, int] | None = None,
) -> Iterable[shapely.geometry.Point]:
    """Yield destination points (in network CRS) matching the category criterion.

    POIs/pt_stops are points and pass through unconditionally — legacy snaps them with no
    proximity gate. Polygon destinations (open_space) expand to pseudo entry points every
    20 m along their exterior rings (legacy ``aos_nodes``), and those entry points are then
    **gated to within 30 m of a street** (legacy ``_06``'s ``ST_DWithin(...,30)``, whence
    ``aos_public_*_nodes_30m_line``). Ungated, a boundary point stranded in a ravine still
    snaps to some edge and lets the park be "reached" from there.

    ``edge_index`` is REQUIRED, not defaulted: an optional gate is a gate that silently
    stops running when a caller forgets it, and this one is the difference between 732 and
    748 reachable Las Palmas parks.

    Entry points are generated in the METRIC network CRS (the 20 m spacing and the 30 m gate
    must be metres; the stored open_space polygons are geographic 4326).

    Under a methodology with ``entrance_first`` a polygon's access is modelled
    entrance-first: where routable edges CROSS its boundary, those crossing
    points are its entrances (a park is entered where a path or street meets its
    edge, not at every 20 m of fence); only a polygon no edge crosses falls back
    to the sampled boundary, and ``stats`` records how many polygons took each
    route so the caller can flag the fallback as low-confidence. Mapped
    ``entrance=*`` / ``barrier=gate`` nodes are the intended next tier; they do
    not yet survive the OSM prefilter, so they are a recorded follow-up rather
    than a silent no-op here."""
    entrance_first = bool(
        policy is not None and getattr(policy, "entrance_first", False)
    )
    for feat in destination_rows:
        if feat.type_slug != dest.type_slug:
            continue
        if not _matches_predicate(feat, dest, policy):
            continue
        geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        if geom.geom_type == "Point":
            yield _reproject(geom, src_crs=src_crs, dst_crs=network_crs)
            continue
        metric_geom = _reproject(geom, src_crs=src_crs, dst_crs=network_crs)
        if entrance_first:
            crossings = _boundary_crossings(
                edge_index, metric_geom, _entry_interval_m(policy)
            )
            if stats is not None:
                stats["entry_polygons"] = stats.get("entry_polygons", 0) + 1
            if crossings:
                if stats is not None:
                    stats["entry_crossing_polygons"] = (
                        stats.get("entry_crossing_polygons", 0) + 1
                    )
                yield from crossings
                continue
            if stats is not None:
                stats["entry_fallback_polygons"] = (
                    stats.get("entry_fallback_polygons", 0) + 1
                )
        yield from _points_near_network(
            edge_index,
            list(_polygon_entry_points(metric_geom, _entry_interval_m(policy))),
            _entry_gate_m(policy),
        )


def _boundary_crossings(
    edge_index: _EdgeIndex,
    polygon: Any,
    interval_m: float = _POLYGON_ENTRY_INTERVAL_M,
) -> list[shapely.geometry.Point]:
    """Points where routable edges cross ``polygon``'s boundary — every ring,
    holes included (an inner courtyard reached by a path is an entrance too).

    Candidate edges come from the edge STRtree; each candidate's geometry is
    intersected with the boundary and the resulting point(s) collected.

    An edge running ALONG the boundary — a street on a park's frontage, one of
    the commonest layouts — is entered ANYWHERE on that frontage, so its
    overlap is sampled at the same published 20 m interval rather than reduced
    to its two endpoints: reducing it would charge a walk to the nearest corner
    (up to half the frontage) for someone standing opposite its middle. Empty
    when no edge touches the boundary, which is the caller's fallback signal."""
    if edge_index.tree is None:
        return []
    boundary = polygon.boundary
    if boundary.is_empty:
        return []
    import numpy as np

    candidates = np.atleast_1d(edge_index.tree.query(boundary, predicate="intersects"))
    points: list[shapely.geometry.Point] = []
    for ei in candidates:
        crossing = edge_index.geoms[int(ei)].intersection(boundary)
        if crossing.is_empty:
            continue
        for part in getattr(crossing, "geoms", [crossing]):
            if part.geom_type == "Point":
                points.append(part)
            elif part.geom_type == "LineString":
                points.extend(_sample_along(part, interval_m))
    return points


def _sample_along(line: Any, interval_m: float) -> list[shapely.geometry.Point]:
    """Points every ``interval_m`` along ``line``, both ends included. A line
    shorter than one interval yields its two endpoints."""
    length = float(line.length)
    if length <= interval_m:
        return [
            shapely.geometry.Point(line.coords[0]),
            shapely.geometry.Point(line.coords[-1]),
        ]
    out = [line.interpolate(distance) for distance in _frange(0.0, length, interval_m)]
    out.append(shapely.geometry.Point(line.coords[-1]))
    return out


def _frange(start: float, stop: float, step: float) -> Iterable[float]:
    value = start
    while value < stop:
        yield value
        value += step


def _matches_predicate(feat: Any, dest: _DestSpec, policy: Any = None) -> bool:
    """Apply the destination spec's predicate against ``attributes_json``.

    Under a methodology with ``gtfs_coverage_gate`` the frequent-service
    predicates also require the stop's ``service_coverage`` (share of requested
    analysis dates with in-window service) to reach the gate — a stop served two
    days in ten used to pass on its served-days headway alone. A stop measured on a
    single day (``coverage_unmeasured``: a share of one day says nothing of the others)
    does not reach it. A stop whose record predates the coverage attribute (``None``,
    no ``coverage_unmeasured``) passes on headway only and is left to the loader's
    re-derive to fill in; the gate never invents a coverage it cannot read."""
    attrs = getattr(feat, "attributes_json", {}) or {}
    if dest.predicate_kind == "all":
        return True
    if dest.predicate_kind == "category":
        return attrs.get("category_id") == dest.criterion
    if dest.predicate_kind == "area_ha_ge":
        try:
            area = float(attrs.get("area_ha", 0))
            if getattr(policy, "large_open_space_strict", False):
                return area > float(dest.criterion)
            return area >= float(dest.criterion)
        except (TypeError, ValueError):
            return False
    if dest.predicate_kind == "headway_le":
        hw = attrs.get("headway_min")
        if hw is None:
            return False
        try:
            frequent = float(hw) <= float(dest.criterion)
        except (TypeError, ValueError):
            return False
        gate = getattr(policy, "gtfs_coverage_gate", None)
        coverage = attrs.get("service_coverage")
        if frequent and gate is not None and attrs.get("coverage_unmeasured") is True:
            return False
        if frequent and gate is not None and coverage is not None:
            try:
                return float(coverage) >= float(gate)
            except (TypeError, ValueError):
                return False
        return frequent
    raise ValueError(f"unknown predicate_kind {dest.predicate_kind!r}")


# ---------------------------------------------------------------------
# Distance producers (8 × scalar ``direct`` indicators).
# ---------------------------------------------------------------------


def _distance_kernel(
    inputs: dict[str, Any],
    params: DistanceProducerParams,
    dest: _DestSpec,
    kernel_ctx: IndicatorContext | None = None,
) -> IndicatorResultBatch | list[IndicatorResultRow]:
    """Shared body for every distance producer: load the shared routing graph,
    snap sample points, run that category's multi-source Dijkstra, return one
    distance (or null) per sample point as a batch."""
    # getattr, not attribute access: direct kernel calls pass partial context
    # fakes (a supported test pattern) and a missing policy means legacy_v0.
    policy = getattr(kernel_ctx, "methodology", None)
    shared_artifacts = None if kernel_ctx is None else kernel_ctx.shared_artifacts
    ctx = _prepare_routing(inputs, shared_artifacts, policy=policy)
    if ctx is None:
        return []

    field = nearest_destination_field(
        network_key=str(ctx.sentinel.attributes_json.get("artifact_sha256", "")),
        rx_graph=ctx.rx_graph,
        edge_index=ctx.edge_index,
        network_crs=ctx.net_crs,
        destination_rows=inputs["destinations"],
        destination=dest,
        max_distance_m=params.accessibility_distance_m,
        policy=policy,
        shared_artifacts=shared_artifacts,
    )
    stats = field.stats
    entry_lineage = _entry_model_lineage(stats)
    entry_quality: QualityFlag = (
        "low_coverage" if _entry_model_all_fallback(stats) else "ok"
    )
    samples = ctx.samples
    if not field.found:
        # No destinations of this category in the AOI (e.g. a no-GTFS project
        # has no pt_stop features) → null on every sample point.
        return IndicatorResultBatch(
            feature_ids=samples.ids,
            values=[0.0] * len(samples.ids),
            nulls=[True] * len(samples.ids),
            null_lineage_json={"reason": "no_destination_in_aoi"},
        )

    import numpy as np

    unsnapped = stats.get("unsnapped_destinations", 0)
    distance = _sample_distances(
        field.distances,
        samples,
        two_node=params.sample_point_snap == "two_node_interpolation",
    )
    return IndicatorResultBatch(
        feature_ids=samples.ids,
        values=distance.tolist(),
        quality_flag=entry_quality,
        lineage_json={
            "category": dest.criterion or dest.predicate_kind,
            "max_distance_m": params.accessibility_distance_m,
            "snap": params.sample_point_snap,
            **({"unsnapped_destinations": unsnapped} if unsnapped else {}),
            **entry_lineage,
        },
        # A destination exists in the AOI but none is reachable from this
        # sample point within the search radius.
        nulls=np.isinf(distance).tolist(),
        null_lineage_json={"reason": "beyond_max_distance"},
    )


def _sample_distances(
    node_distance: Any, samples: _SampleArrays, *, two_node: bool
) -> Any:
    """Each sample point's distance to the nearest destination, ``inf`` where
    none is within reach, from the field's distances over nodes (``inf``
    beyond reach).

    Two-node interpolation (legacy ``setup_sp.create_full_nodes``): a point
    on an endpoint (offset 0) takes that node's distance; otherwise the
    smaller of ``node distance + along-edge offset`` over the endpoints within
    reach (the first on a tie), and ``inf`` when neither is. The result is not
    re-clipped to the search radius — legacy keeps ``node_dist + offset`` and
    the score thresholds it downstream. A point without endpoint metadata, or nearest-node snapping,
    reads its snapped node."""
    import numpy as np

    snapped = node_distance[samples.node]
    if not two_node:
        return snapped
    v1 = np.where(samples.n1 >= 0, node_distance[samples.n1], np.inf)
    v2 = np.where(samples.n2 >= 0, node_distance[samples.n2], np.inf)
    has1, has2 = np.isfinite(v1), np.isfinite(v2)
    p1 = v1 + samples.n1_distance
    p2 = v2 + samples.n2_distance
    nearest = np.where(
        has1 & has2,
        np.where(p2 < p1, p2, p1),
        np.where(has1, p1, np.where(has2, p2, np.inf)),
    )
    interpolated = np.where(
        samples.n1_distance == 0,
        v1,
        np.where(samples.n2_distance == 0, v2, nearest),
    )
    return np.where(samples.has_endpoints, interpolated, snapped)


@dataclass(frozen=True)
class DestinationField:
    """One destination category routed over one network.

    ``distances`` is a read-only float64 array over the graph's nodes — the
    distance to the category's nearest destination, ``inf`` beyond reach — and
    ``stats`` carries the counts producers put into lineage (entry model,
    unsnapped destinations). ``found`` is False when the category has no
    destination in the AOI at all, which producers report differently from
    "none within reach"; ``distances`` is then ``None``."""

    found: bool
    distances: Any
    stats: Mapping[str, int]

    def node_distances(self) -> dict[int, float]:
        """``{node: distance}`` within reach, as the consumer's own dict: the
        shared field stays a compact array for the whole phase."""
        return reached_distances(self.distances)


def nearest_destination_field(
    *,
    network_key: str,
    rx_graph: Any,
    edge_index: _EdgeIndex,
    network_crs: str,
    destination_rows: list[Any],
    destination: _DestSpec,
    max_distance_m: float,
    policy: Any,
    shared_artifacts: RunScopedArtifactCache | None,
) -> DestinationField:
    """The category's nearest-destination field, computed once per run.

    The sample-point producer and the grid producer of a category ask the same
    question — same network, destinations, radius and methodology — and differ
    only in how they read the answer at their origins. Each used to prepare the
    destinations and run the search itself: on London, four of the five
    categories were routed twice, open-space entry points generated twice.

    ``destination_rows`` is keyed by identity: the resolver shares one frozen
    input object per feature type across the phase, as ``routing_prep`` relies
    on too. The methodology enters by version, like the other shared routing
    artifacts, because one run has exactly one."""

    def compute() -> DestinationField:
        stats: dict[str, int] = {}
        destinations = list(
            _filter_destinations(
                destination_rows,
                destination,
                _CURATED_CRS,
                network_crs,
                edge_index=edge_index,
                policy=policy,
                stats=stats,
            )
        )
        if not destinations:
            return DestinationField(False, None, MappingProxyType(stats))
        distances = nearest_destination_distances(
            rx_graph=rx_graph,
            edge_index=edge_index,
            destinations=destinations,
            max_distance_m=max_distance_m,
            policy=policy,
            stats=stats,
        )
        return DestinationField(True, distances, MappingProxyType(stats))

    if shared_artifacts is None:
        return compute()
    key = (
        network_key,
        id(destination_rows),
        destination,
        float(max_distance_m),
        getattr(policy, "version", None),
    )
    return shared_artifacts.get_or_compute("nearest_destination", key, compute)


def _entry_model_lineage(stats: Mapping[str, int] | None) -> dict[str, Any]:
    """Per-category entry-model counts for row lineage (v1 polygon
    destinations only; empty otherwise)."""
    if not stats or not stats.get("entry_polygons"):
        return {}
    return {
        "entry_model": {
            "crossing": stats.get("entry_crossing_polygons", 0),
            "sampled_boundary": stats.get("entry_fallback_polygons", 0),
        }
    }


def _entry_model_all_fallback(stats: Mapping[str, int] | None) -> bool:
    """True when EVERY polygon destination of the category took the sampled-
    boundary fallback — no routable edge crosses any of them, so the category's
    access is entirely the low-confidence model and its rows say so."""
    if not stats:
        return False
    total = stats.get("entry_polygons", 0)
    return total > 0 and stats.get("entry_fallback_polygons", 0) == total


def _build_distance(dest: _DestSpec) -> tuple[dict[str, Any], KernelBody]:
    """The ``indicator(...)`` kwargs + the per-destination kernel body for one
    distance producer. The body closes over ``dest`` (each row routes to a
    different destination category); the per-slug importable-attribute install
    is handled by ``register_from_table``."""

    def body(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> IndicatorResultBatch | list[IndicatorResultRow]:
        return _distance_kernel(inputs, params, dest, ctx)

    kwargs = dict(
        slug=dest.producer_slug,
        name=dest.name,
        description=(
            f"Per-sample-point network distance (m) to the nearest "
            f"{dest.criterion or dest.type_slug!r} destination, via bounded "
            "multi-source Dijkstra over the pedestrian network. Consumed by the "
            "matching Family-1 access-score composite."
        ),
        category="accessibility",
        version="1",
        computation_kind="direct",
        result_grain="sample_point",
        result_storage="intermediate",
        value_type="numeric",
        unit="m",
        valid_min=0.0,
        aggregation_method="mean",
        inputs={
            "network": FeatureInput(feature_type_slug="network"),
            "sample_points": FeatureInput(
                feature_type_slug="sample_point",
                projection="points",
                attribute_keys=SAMPLE_POINT_KEYS,
            ),
            "destinations": FeatureInput(
                feature_type_slug=dest.type_slug,
                required=dest.dest_required,
                projection="spatial",
            ),
        },
        parameters=DistanceProducerParams,
    )
    return kwargs, body


# ---------------------------------------------------------------------
# Density producers (2 × scalar ``direct`` indicators).
# ---------------------------------------------------------------------


#: The methodology's default rule for which nodes can become intersections.
_STORED_STREET_COUNT = "stored_street_count"


def _intersection_rule(ctx: Any) -> str:
    """The methodology's rule for which nodes count as intersections, from an
    indicator context (the default when the context carries no methodology)."""
    return getattr(
        getattr(ctx, "methodology", None),
        "intersection_candidates",
        _STORED_STREET_COUNT,
    )


def _candidate_degrees(graph: Any, rule: str) -> Any:
    """The street count that decides which nodes can become intersections, one
    value per row of ``graph.nodes``.

    ``stored_street_count``: the OSMnx count the network loader stored, made on the
    directed graph before any fold or prune. ``recounted_degree``: legacy GHSCI
    recounts after the fold and the dead-end prune (``_03``, on a graph that holds
    one arc per street, where OSMnx's ``count_streets_per_node`` is each node's
    degree), because the stored count is stale there. Here that is the number of
    edge-table rows that end at the node, a self-loop counting twice, as in
    legacy's."""
    nodes = graph.nodes
    if rule == _STORED_STREET_COUNT:
        return nodes["street_count"]
    if rule != "recounted_degree":
        raise ValueError(f"unknown intersection_candidates rule {rule!r}")
    import numpy as np
    import pandas as pd

    ends = np.concatenate([graph.edges["u"].to_numpy(), graph.edges["v"].to_numpy()])
    return nodes["osmid"].map(pd.Series(ends).value_counts()).fillna(0).astype(int)


def _intersection_points(
    *,
    rx_graph: Any,
    kdtree: Any,
    intersection_count_tolerance_m: float | None,
    graph: Any,
    shared_artifacts: RunScopedArtifactCache | None = None,
    intersection_candidates: str = _STORED_STREET_COUNT,
) -> Any:
    """Intersection locations as an ``(n, 2)`` float array in the graph CRS.

    Published GHSCI v0 (``<float>``, default 12 m): the centroid points of
    ``ox.consolidate_intersections(tolerance=..., rebuild_graph=False,
    dead_ends=False)`` clusters — counted *directly* per polygon downstream
    (legacy ``ST_Contains`` semantics), never snapped back to graph nodes
    (snapping undercounts merged clusters and misattributes centroids across
    cell boundaries). Falls back to the degree≥3 coords if the graph is
    malformed (the realistic osmnx errors only, so KeyboardInterrupt /
    SystemExit are not swallowed).

    Opt-in (``intersection_count_tolerance_m is None``): the coordinates of
    every graph node with degree ≥ 3 (Higgs et al. 2019 flag).

    ``intersection_candidates`` is the methodology's rule for which nodes count
    (:func:`_candidate_degrees`); a graph that is not a table artifact keeps the
    stored count whatever the rule says.

    Pure function of ``(rx_graph, kdtree, tol, graph, rule)``; shared by the density
    producer (``_build_density_node_attrs``) and the ``intersection_count`` /
    ``intersections_per_sqkm`` region covariates so all three match the
    published reference."""
    import numpy as np

    if graph is not None and hasattr(graph, "nodes") and hasattr(graph, "target_crs"):
        degree = _candidate_degrees(graph, intersection_candidates)
        if intersection_count_tolerance_m is None:
            eligible = graph.nodes.loc[degree >= 3, ["x", "y"]]
            if len(eligible) > 0 or rx_graph is None:
                return eligible.to_numpy(dtype=np.float64, copy=True).reshape(-1, 2)
            # Pre-network_v1 compatibility artifacts have no persisted
            # street_count (the table reader supplies 2). Their caller still
            # carries the reconstructed graph, so retain the degree fallback.
            # Production network_v1 artifacts return above without it.
        else:
            tolerance = float(intersection_count_tolerance_m)
            artifact_identity = str(getattr(graph, "artifact_sha256", "")) or (
                f"nodes:{id(graph.nodes)}"
            )
            # A rule other than the default joins the key; the default keeps the
            # key it always had.
            key = (artifact_identity, tolerance) + (
                ()
                if intersection_candidates == _STORED_STREET_COUNT
                else (intersection_candidates,)
            )

            def compute() -> Any:
                result = _consolidate_table_intersections(
                    graph.nodes, tolerance, degree
                )
                # Shared arrays are read-only so a consumer cannot corrupt a later
                # sibling's spatial counts through the memo.
                result.setflags(write=False)
                return result

            if shared_artifacts is None:
                return compute()
            return shared_artifacts.get_or_compute("intersection_points", key, compute)
    if intersection_count_tolerance_m is not None and graph is not None:
        import osmnx as ox

        clusters: Any = None
        try:
            clusters = ox.consolidate_intersections(
                graph,
                tolerance=float(intersection_count_tolerance_m),
                rebuild_graph=False,
                dead_ends=False,
            )
        except (ValueError, KeyError, AttributeError, RuntimeError, ImportError):
            clusters = None
        if clusters is not None and len(clusters) > 0:
            return np.array(
                [(pt.x, pt.y) for pt in clusters.geometry], dtype=np.float64
            )
    degree_ge3 = [
        kdtree.data[int(idx)]
        for idx in rx_graph.node_indices()
        if rx_graph.degree(idx) >= 3
    ]
    return np.array(degree_ge3, dtype=np.float64).reshape(-1, 2)


def _consolidate_table_intersections(
    nodes: Any, tolerance_m: float, degree: Any = None
) -> Any:
    """Consolidate eligible table-native nodes without one global overlay.

    OSMnx's published consolidation semantics are retained exactly: buffer
    every non-dead-end node by ``tolerance_m``, dissolve touching buffers, and
    return each dissolved polygon's centroid. The former implementation sent
    the complete city to GEOS as one ``union_all`` operation, whose overlay
    cost and peak memory grow badly on metropolitan networks.

    A cKDTree radius join first partitions the buffers into independent
    connected components. Components farther than ``2 * tolerance`` cannot
    intersect, so dissolving each component separately is mathematically
    equivalent to the global union while bounding every overlay working set.
    The polygon union remains necessary for the exact legacy centroid (the
    arithmetic mean is not equivalent for overlapping buffers).

    ``degree`` is each node's street count (default: the stored ``street_count``);
    nodes with one street or none are dead ends and are left out.
    """
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.spatial import cKDTree

    if degree is None:
        degree = nodes["street_count"]
    eligible = nodes.loc[degree > 1, ["x", "y"]]
    coordinates = eligible.to_numpy(dtype=np.float64, copy=False)
    size = len(coordinates)
    if size == 0:
        return np.empty((0, 2), dtype=np.float64)
    if size == 1:
        return np.array(coordinates, dtype=np.float64, copy=True)

    candidate_pairs = cKDTree(coordinates).query_pairs(
        2.0 * tolerance_m,
        output_type="ndarray",
    )
    if len(candidate_pairs) == 0:
        return np.array(coordinates, dtype=np.float64, copy=True)

    adjacency = coo_matrix(
        (
            np.ones(len(candidate_pairs), dtype=np.uint8),
            (candidate_pairs[:, 0], candidate_pairs[:, 1]),
        ),
        shape=(size, size),
    ).tocsr()
    _component_count, labels = connected_components(adjacency, directed=False)
    order = np.argsort(labels, kind="stable")
    boundaries = np.flatnonzero(np.diff(labels[order])) + 1
    components = np.split(order, boundaries)

    centroids: list[tuple[float, float]] = []
    singleton_indices = np.fromiter(
        (int(component[0]) for component in components if len(component) == 1),
        dtype=np.int64,
    )
    # Preserve GEOS's legacy buffered-polygon centroid coordinates even for
    # isolated nodes (important for boundary-exclusive ST_Contains parity),
    # but cap the live geometry batch so a sparse million-node network cannot
    # recreate the former all-city peak.
    for start in range(0, len(singleton_indices), 50_000):
        singleton_coordinates = coordinates[singleton_indices[start : start + 50_000]]
        singleton_buffers = shapely.buffer(
            shapely.points(
                singleton_coordinates[:, 0],
                singleton_coordinates[:, 1],
            ),
            tolerance_m,
            quad_segs=16,
        )
        singleton_centroids = shapely.centroid(singleton_buffers)
        centroids.extend(
            zip(
                map(float, shapely.get_x(singleton_centroids)),
                map(float, shapely.get_y(singleton_centroids)),
                strict=True,
            )
        )
    clustered = [component for component in components if len(component) > 1]

    def dissolve(batch: list[Any]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for component in batch:
            component_coordinates = coordinates[component]
            # Build buffers one connected component at a time. GeoPandas.buffer
            # uses 16 quadrant segments, so pin that value for legacy parity.
            # The largest live geometry batch is one local cluster rather than
            # all metropolitan nodes, which is the peak-memory improvement.
            component_buffers = shapely.buffer(
                shapely.points(
                    component_coordinates[:, 0],
                    component_coordinates[:, 1],
                ),
                tolerance_m,
                quad_segs=16,
            )
            merged = shapely.union_all(component_buffers)
            polygons = list(merged.geoms) if hasattr(merged, "geoms") else [merged]
            out.extend(
                (float(polygon.centroid.x), float(polygon.centroid.y))
                for polygon in polygons
            )
        return out

    workers = _consolidation_workers(len(clustered))
    if workers == 1:
        centroids.extend(dissolve(clustered))
    else:
        # Contiguous batches, reassembled in submission order: every cluster
        # is dissolved exactly as before and the centroids come back in the
        # sequential order, so the array is bit-identical. GEOS runs outside
        # the GIL; London's 75k clusters took 10.2 s one at a time.
        from concurrent.futures import ThreadPoolExecutor

        size = -(-len(clustered) // (workers * 8))
        batches = [
            clustered[start : start + size] for start in range(0, len(clustered), size)
        ]
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="consolidate"
        ) as pool:
            for part in pool.map(dissolve, batches):
                centroids.extend(part)
    return np.asarray(centroids, dtype=np.float64).reshape(-1, 2)


#: Threads for the per-cluster dissolve, and the cluster count below which it
#: stays on the calling thread: a small city has a few hundred clusters and
#: would pay the pool's start-up for nothing.
_CONSOLIDATION_MAX_WORKERS = 8
_CONSOLIDATION_PARALLEL_MIN_CLUSTERS = 2_000


def _consolidation_workers(clusters: int) -> int:
    import os

    if clusters < _CONSOLIDATION_PARALLEL_MIN_CLUSTERS:
        return 1
    return max(1, min(_CONSOLIDATION_MAX_WORKERS, os.cpu_count() or 1))


def _cell_polygons(
    cells: list[Any], *, grid_cells_crs: str, network_crs: str, exact_bounds: bool
) -> Any:
    """The cells as polygons in the network's CRS.

    By default the stored footprints reprojected from EPSG:4326, whose round trip moves
    an edge by about a millimetre in some projections. With ``exact_bounds`` (the
    methodology's ``cell_bounds="lattice"``) the cell's own box, stamped by the grid
    loader in the CRS the grid was built in, when every cell has one in the network's CRS:
    legacy's polygon bit for bit, so a node or an intersection a millimetre from an edge
    lands where legacy's ``ST_Intersects`` and ``ST_Contains`` put it. Otherwise the
    footprints, as before."""
    if exact_bounds:
        from ghsci.spatial.cell_bounds import exact_cell_polygons

        exact = exact_cell_polygons(
            [getattr(feat, "attributes_json", None) for feat in cells], network_crs
        )
        if exact is not None:
            return exact
    return reproject_many(
        shapely.from_wkb([feat.geometry_wkb_hex for feat in cells]),
        src_crs=grid_cells_crs,
        dst_crs=network_crs,
    )


def points_per_polygon(
    points: Any, polygons: Any, *, predicate: Literal["contains", "intersects"]
) -> Any:
    """How many of ``points`` (an ``(n, 2)`` array) each polygon holds, as an int
    array, by the spatial ``predicate`` (``"contains"``: boundary-exclusive, as
    PostGIS ``ST_Contains``; ``"intersects"``: boundary-inclusive, ``ST_Intersects``)."""
    import numpy as np
    from shapely.strtree import STRtree

    tree = STRtree(np.asarray(shapely.points(np.asarray(points).reshape(-1, 2))))
    return np.bincount(
        tree.query(polygons, predicate=predicate)[0], minlength=len(polygons)
    )


def cell_intersection_counts(points: Any, polygons: Any) -> Any:
    """Intersection POINTS in each polygon, as an int array: legacy ``ST_Contains``
    (boundary-exclusive, so a centroid on a shared edge is in neither cell and is
    not double-counted), not nodes flagged by snapping. Shared by the
    neighbourhood densities and the per-cell ``grid_intersection_*`` indicators."""
    return points_per_polygon(points, polygons, predicate="contains")


def _build_density_node_attrs(
    *,
    rx_graph: Any,
    kdtree: Any,
    grid_cells: list[Any],
    cell_pop: dict[Any, float],
    grid_cells_crs: str,
    network_crs: str,
    intersection_count_tolerance_m: float | None,
    graph: Any,
    shared_artifacts: RunScopedArtifactCache | None = None,
    intersection_candidates: str = _STORED_STREET_COUNT,
    exact_cell_bounds: bool = False,
) -> tuple[
    dict[int, list[Any]],
    dict[Any, float],
    dict[Any, float],
]:
    """Pre-compute the per-node→cell map and per-cell densities for the
    ``unique_cell_mean`` neighbourhood density. Ported from the former
    AccessibilityLoader; ``grid_cells`` are resolved feature rows and
    ``cell_pop`` is the ``{cell_id: population}`` projection.

    The per-cell intersection density (``cell_int_per_sqkm``) counts the
    intersection POINTS contained by each cell — legacy ``ST_Contains``
    semantics (boundary-exclusive), matching v0's ``st_contains(h.geom,
    i.geom)`` per-cell count.

    Every grid cell maps nodes, whether or not its population is known: a
    cell's population density is NaN ("unknown") when it has no population
    value, and the search skips NaN per column, so an unknown population never
    removes a cell's intersections from intersection density (legacy averages
    each field over its own non-null cells the same way). A cell without a
    usable ``area_km2`` has no density of either kind."""
    intersection_pts = _intersection_points(
        rx_graph=rx_graph,
        kdtree=kdtree,
        intersection_count_tolerance_m=intersection_count_tolerance_m,
        graph=graph,
        shared_artifacts=shared_artifacts,
        intersection_candidates=intersection_candidates,
    )

    cell_pop_per_sqkm: dict[Any, float] = {}
    cell_int_per_sqkm: dict[Any, float] = {}

    import numpy as np
    from shapely.strtree import STRtree

    node_indices = np.asarray(rx_graph.node_indices(), dtype=np.int64)
    node_points = np.asarray(shapely.points(np.asarray(kdtree.data)[node_indices]))
    node_tree = STRtree(node_points)

    cells = [
        feat for feat in grid_cells if getattr(feat, "type_slug", None) == "grid_cell"
    ]
    if not cells:
        return {}, cell_pop_per_sqkm, cell_int_per_sqkm
    # One WKB decode, one PROJ call and one query per tree for the whole grid,
    # with the same predicates the per-cell loop evaluated one cell at a time.
    polygons = _cell_polygons(
        cells,
        grid_cells_crs=grid_cells_crs,
        network_crs=network_crs,
        exact_bounds=exact_cell_bounds,
    )
    cell_pos, node_pos = node_tree.query(polygons, predicate="intersects")
    covered = shapely.covers(polygons[cell_pos], node_points[node_pos])
    cell_pos, node_pos = cell_pos[covered], node_pos[covered]
    int_counts = cell_intersection_counts(intersection_pts, polygons)
    for feat, in_cell_int_count in zip(cells, int_counts.tolist(), strict=True):
        attrs = getattr(feat, "attributes_json", None) or {}
        area_km2 = attrs.get("area_km2")
        if area_km2 and area_km2 > 0:
            population = cell_pop.get(feat.id)
            cell_pop_per_sqkm[feat.id] = (
                math.nan if population is None else population / area_km2
            )
            cell_int_per_sqkm[feat.id] = in_cell_int_count / area_km2

    # Legacy v0 assigns each node exactly ONE grid_id (a single spatial join).
    # Grid cells tessellate, so a node lands in two cells only on a shared
    # boundary (``covers`` is boundary-inclusive); the first cell in iteration
    # order wins, deterministic across re-applies — keeping the list
    # single-valued avoids double-counting boundary nodes in the
    # ``unique_cell_mean`` ``touched`` average.
    order = np.lexsort((cell_pos, node_pos))
    first = order[np.flatnonzero(np.diff(node_pos[order], prepend=-1))]
    node_to_cells = {
        node: [cells[position].id]
        for node, position in zip(
            node_indices[node_pos[first]].tolist(),
            cell_pos[first].tolist(),
            strict=True,
        )
    }

    return (
        node_to_cells,
        cell_pop_per_sqkm,
        cell_int_per_sqkm,
    )


def _known_mean(values: Iterable[float]) -> float:
    """``math.fsum`` mean of the non-NaN ``values`` (the search kernel's rule, bit
    for bit); NaN when there are none."""
    known = [value for value in values if not math.isnan(value)]
    return math.fsum(known) / len(known) if known else math.nan


# Per-sample density values are computed once for both producers through the
# same run-scoped artifact tier used by routing preparation and intersections.
_DensityPerSample = dict[Any, tuple[float, float]]


def _density_per_sample(
    ctx: _RoutingCtx,
    *,
    grid_cells: list[Any],
    cell_pop: dict[Any, float],
    params: DensityProducerParams,
    shared_artifacts: RunScopedArtifactCache | None = None,
    intersection_candidates: str = _STORED_STREET_COUNT,
    exact_cell_bounds: bool = False,
) -> _DensityPerSample:
    """``{sample_point_id: (pop_density, intersection_density)}`` — both metrics
    in a single pass, memoized (thread-safely) so the two density producers share
    it. The network artifact pins the sample-point set (they're derived from it),
    so the key need not enumerate sample points."""

    def compute() -> _DensityPerSample:
        return _compute_density_per_sample(
            ctx,
            grid_cells=grid_cells,
            cell_pop=cell_pop,
            params=params,
            shared_artifacts=shared_artifacts,
            intersection_candidates=intersection_candidates,
            exact_cell_bounds=exact_cell_bounds,
        )

    if shared_artifacts is None:
        return compute()
    # Canonical inputs are frozen and single-flight-shared for exactly the same
    # orchestration phase as this derived cache. Their run-local identities are
    # therefore safe key components and avoid sorting + serialising a city-scale
    # population mapping merely to discover that the sibling producer has the
    # same object. Include both geometry and population identities so scenario
    # overlays cannot cross-hit.
    key = (
        (
            str(ctx.sentinel.attributes_json.get("artifact_sha256", "")),
            id(grid_cells),
            id(cell_pop),
            params.density_buffer_m,
            repr(params.intersection_count_tolerance_m),
            params.sample_point_snap,
        )
        + (
            ()
            if intersection_candidates == _STORED_STREET_COUNT
            else (intersection_candidates,)
        )
        + (("exact_cell_bounds",) if exact_cell_bounds else ())
    )
    return shared_artifacts.get_or_compute("density_per_sample", key, compute)


def _densities_for_nodes(
    ctx: _RoutingCtx,
    nodes: list[int],
    *,
    node_to_cells: dict[int, list[Any]],
    cell_pop_per_sqkm: dict[Any, float],
    cell_int_per_sqkm: dict[Any, float],
    buffer_m: float,
) -> dict[int, tuple[float, float]]:
    """``{node_idx: (pop_density, intersection_density)}`` for ``nodes``.

    The per-node value is the ``unique_cell_mean``: the mean density over the
    DISTINCT grid cells reachable within ``buffer_m``, each column over the
    cells that hold a value in it (NaN when none do). The search reduces it
    per source as it goes (``reached_cell_means``).

    **Bit-exact.** The mean is ``math.fsum(densities) / count``: correctly
    rounded, and therefore independent of the order the search reaches the
    cells in.
    """
    if not nodes:
        return {}
    import numpy as np

    # Dense cell indices. ``cell_pop_per_sqkm``/``cell_int_per_sqkm`` are keyed
    # by cell id and may be MISSING a cell that node_to_cells references (a cell
    # with no usable area still maps nodes). Missing is unknown, not zero: NaN,
    # which the search leaves out of that column's mean (and its divisor).
    cell_index: dict[Any, int] = {}
    pair_nodes: list[int] = []
    pair_cells: list[int] = []
    for node, cells in node_to_cells.items():
        for cell in cells:
            idx = cell_index.get(cell)
            if idx is None:
                idx = len(cell_index)
                cell_index[cell] = idx
            pair_nodes.append(int(node))
            pair_cells.append(idx)
    densities = np.zeros((len(cell_index), 2), dtype=np.float64)
    for cell, idx in cell_index.items():
        densities[idx] = (
            cell_pop_per_sqkm.get(cell, math.nan),
            cell_int_per_sqkm.get(cell, math.nan),
        )
    # node -> cells as CSR over the graph's node indices.
    node_of_pair = np.asarray(pair_nodes, dtype=np.int64)
    n_nodes = ctx.rx_graph.num_nodes()
    cell_ptr = np.zeros(n_nodes + 1, dtype=np.int64)
    np.cumsum(np.bincount(node_of_pair, minlength=n_nodes), out=cell_ptr[1:])
    cell_idx = np.asarray(pair_cells, dtype=np.int32)[
        np.argsort(node_of_pair, kind="stable")
    ]

    means = reached_cell_means(
        ctx.rx_graph,
        nodes,
        cell_ptr=cell_ptr,
        cell_idx=cell_idx,
        values=densities,
        max_distance_m=buffer_m,
    )
    return dict(
        zip(
            (int(node) for node in nodes),
            zip(means[:, 0].tolist(), means[:, 1].tolist(), strict=True),
            strict=True,
        )
    )


def _compute_density_per_sample(
    ctx: _RoutingCtx,
    *,
    grid_cells: list[Any],
    cell_pop: dict[Any, float],
    params: DensityProducerParams,
    shared_artifacts: RunScopedArtifactCache | None = None,
    intersection_candidates: str = _STORED_STREET_COUNT,
    exact_cell_bounds: bool = False,
) -> _DensityPerSample:
    """Cold-cache body of :func:`_density_per_sample`."""
    (
        node_to_cells,
        cell_pop_per_sqkm,
        cell_int_per_sqkm,
    ) = _build_density_node_attrs(
        rx_graph=ctx.rx_graph,
        kdtree=ctx.kdtree,
        grid_cells=grid_cells,
        cell_pop=cell_pop,
        grid_cells_crs=_CURATED_CRS,
        network_crs=ctx.net_crs,
        intersection_count_tolerance_m=params.intersection_count_tolerance_m,
        graph=ctx.network,
        shared_artifacts=shared_artifacts,
        intersection_candidates=intersection_candidates,
        exact_cell_bounds=exact_cell_bounds,
    )

    buffer_m = params.density_buffer_m

    two_node = params.sample_point_snap == "two_node_interpolation"

    # Many sample points snap to the same network node — run the bounded buffer
    # Dijkstra once per *distinct* node, not once per sample point. The two-node
    # path needs each endpoint's per-node density, so both density and reach are
    # memoized per node.
    #
    # The distinct nodes are known before any of them is needed, so they go to
    # ``_densities_for_nodes`` in ONE call.
    nodes_to_reach: set[int] = set()
    for sp_id, source_node in ctx.sp_node_ids:
        endpoints = ctx.sp_endpoints.get(sp_id) if two_node else None
        if endpoints is None:
            nodes_to_reach.add(source_node)
            continue
        if endpoints.n1_idx is not None:
            nodes_to_reach.add(endpoints.n1_idx)
        if endpoints.n2_idx is not None:
            nodes_to_reach.add(endpoints.n2_idx)

    density_by_node = _densities_for_nodes(
        ctx,
        sorted(nodes_to_reach),
        node_to_cells=node_to_cells,
        cell_pop_per_sqkm=cell_pop_per_sqkm,
        cell_int_per_sqkm=cell_int_per_sqkm,
        buffer_m=buffer_m,
    )
    reach_by_node: dict[int, set[int]] = {}

    def _reach(source_node: int) -> set[int]:
        cached_reach = reach_by_node.get(source_node)
        if cached_reach is None:
            # Not prefetched: a two-node sample point whose interpolation came
            # back None falls back to its snapped node, which the prefetch does
            # not enumerate. Rare, so a single-source search is right.
            cached_reach = _reachable_nodes(
                ctx.rx_graph, source_node, max_distance_m=buffer_m
            )
            reach_by_node[source_node] = cached_reach
        return cached_reach

    def _node_density(node_idx: int) -> tuple[float, float]:
        """Per-node neighbourhood density (the legacy ``nodes_simple`` value):
        the mean of the densities of the grid cells reachable within the buffer
        (``unique_cell_mean``). Memoized per node."""
        cached = density_by_node.get(node_idx)
        if cached is not None:
            return cached
        reachable = _reach(node_idx)
        touched = {c for n in reachable if n in node_to_cells for c in node_to_cells[n]}
        result = (
            _known_mean(cell_pop_per_sqkm.get(c, math.nan) for c in touched),
            _known_mean(cell_int_per_sqkm.get(c, math.nan) for c in touched),
        )
        density_by_node[node_idx] = result
        return result

    out: _DensityPerSample = {}
    for sp_id, source_node in ctx.sp_node_ids:
        endpoints = ctx.sp_endpoints.get(sp_id) if two_node else None
        if endpoints is not None:
            node_value: dict[int, tuple[float, float]] = {}
            if endpoints.n1_idx is not None:
                node_value[endpoints.n1_idx] = _node_density(endpoints.n1_idx)
            if endpoints.n2_idx is not None:
                node_value[endpoints.n2_idx] = _node_density(endpoints.n2_idx)
            interp = _interpolate_density(endpoints, node_value)
            # Endpoints both unavailable → fall back to the snapped node.
            out[sp_id] = interp if interp is not None else _node_density(source_node)
        else:
            out[sp_id] = _node_density(source_node)

    # The run-scoped artifact cache shares values by reference. Freeze the
    # mapping so sibling producers cannot mutate one another's derived state.
    return cast("_DensityPerSample", FrozenDict(out))


def _density_kernel(
    inputs: dict[str, Any],
    params: DensityProducerParams,
    attribute_kind: str,
    kernel_ctx: IndicatorContext | None = None,
) -> IndicatorResultBatch | list[IndicatorResultRow]:
    """Per-sample-point neighbourhood density (population or intersection) within
    ``density_buffer_m`` network distance. Both densities are computed together
    by ``_density_per_sample`` (memoized — the second producer reuses the first's
    single pass); ``attribute_kind`` selects which to emit."""
    shared_artifacts = None if kernel_ctx is None else kernel_ctx.shared_artifacts
    # Same policy as the distance producers so the shared routing prep is
    # built ONCE per run (its cache key carries the version). Density itself
    # is scale-invariant — its endpoint weights are offset RATIOS — so this is
    # consistency and cost, not science.
    policy = getattr(kernel_ctx, "methodology", None)
    ctx = _prepare_routing(inputs, shared_artifacts, policy=policy)
    if ctx is None:
        return []
    per_sample = _density_per_sample(
        ctx,
        grid_cells=inputs["grid_cells"],
        cell_pop=inputs["pop"],
        params=params,
        shared_artifacts=shared_artifacts,
        intersection_candidates=_intersection_rule(kernel_ctx),
        exact_cell_bounds=getattr(policy, "cell_bounds", "footprint") == "lattice",
    )
    idx = 0 if attribute_kind == "population" else 1
    values = [both[idx] for both in per_sample.values()]
    return IndicatorResultBatch(
        feature_ids=list(per_sample),
        values=values,
        lineage_json={"buffer_m": params.density_buffer_m},
        # No reached cell holds a value: unknown, never 0 people or 0 junctions.
        nulls=[math.isnan(value) for value in values],
        null_lineage_json={
            "buffer_m": params.density_buffer_m,
            "reason": "no_reached_cell_with_a_value",
        },
    )


def _build_density(
    row: tuple[str, str, str, str],
) -> tuple[dict[str, Any], KernelBody]:
    """The ``indicator(...)`` kwargs + the per-producer kernel body for one
    density producer. The body closes over ``attribute_kind`` (population vs
    intersection — both computed in one memoized pass); the per-slug
    importable-attribute install is handled by ``register_from_table``."""
    slug, name, attribute_kind, unit = row

    def body(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> IndicatorResultBatch | list[IndicatorResultRow]:
        return _density_kernel(inputs, params, attribute_kind, ctx)

    kwargs = dict(
        slug=slug,
        name=name,
        description=(
            f"Local neighbourhood {attribute_kind} density at each sample point: "
            f"the mean {attribute_kind} density of the grid cells reachable within "
            "the network buffer (default 1 km, Higgs et al. 2019) by bounded "
            "Dijkstra over the pedestrian network. Rolled up to grid_cell + "
            "region; consumed by the walkability composite."
        ),
        # Symmetric metric family (population vs intersection); the grid + region
        # roll-ups inherit it via their aggregate ``grouped_by`` edges.
        metric_family=f"neighbourhood_{attribute_kind}_density",
        category="density",
        version="1",
        computation_kind="direct",
        result_grain="sample_point",
        result_storage="intermediate",
        value_type="numeric",
        unit=unit,
        valid_min=0.0,
        aggregation_method="mean",
        inputs={
            "network": FeatureInput(feature_type_slug="network"),
            "sample_points": FeatureInput(
                feature_type_slug="sample_point",
                projection="points",
                attribute_keys=SAMPLE_POINT_KEYS,
            ),
            "grid_cells": FeatureInput(
                feature_type_slug="grid_cell", projection="spatial"
            ),
            "pop": ObservationInput(
                attribute_key="population_total",
                feature_type_slug="grid_cell",
                projection="values",
            ),
        },
        parameters=DensityProducerParams,
    )
    return kwargs, body


# Materialize every producer at import. The decorator registers each into
# ``indicator_registry``.
_REGISTERED = (
    *register_from_table(DESTINATION_CATEGORIES, _build_distance, module=__name__),
    *register_from_table(_DENSITY_PRODUCERS, _build_density, module=__name__),
)


__all__ = [
    "DESTINATION_CATEGORIES",
    "DensityProducerParams",
    "DistanceProducerParams",
]
