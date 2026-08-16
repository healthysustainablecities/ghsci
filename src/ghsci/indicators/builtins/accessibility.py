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
run-scoped routing-prep cache shares one rustworkx graph template, KDTree,
edge STRtree, and sample-point snap across the ~10 sibling producers. Each
producer receives only a private native rustworkx copy for super-source routing.

**Null metrics**: a sample point with no destination reachable within the search
radius (or a category with zero destinations in the AOI) yields a
``quality_flag="null"`` row. The downstream ``ObservationInput``/
``IndicatorResultInput(projection="values")`` path filters NULLs at the SQL
level, so the soft-threshold scorer naturally lands at "no access" — matching
the legacy loader's null-observation behaviour.
"""

from __future__ import annotations

import hashlib
import math
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, cast

import shapely.geometry
import shapely.wkb

from ghsci.indicators.builtins._accessibility_config import (
    _CURATED_CRS,
    _DENSITY_PRODUCERS,
    DESTINATION_CATEGORIES,
    DensityProducerParams,
    DistanceProducerParams,
    _DestSpec,
)
from ghsci.indicators.builtins._accessibility_core import (
    _batch_nearest_distance,
    _build_edge_index_tables,
    _build_rx_network_tables,
    _EdgeIndex,
    _interpolate_density,
    _interpolate_distance,
    _points_near_network,
    _reachable_nodes,
    _reachable_nodes_batch,
    _reproject,
    _snap_points_to_nodes,
    _SPEndpoints,
)
from ghsci.indicators.builtins._accessibility_core import (
    _build_edge_index as _build_edge_index,
)
from ghsci.indicators.builtins._accessibility_core import (
    _build_rx_network as _build_rx_network,
)
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultRow,
    ObservationInput,
)

# ---------------------------------------------------------------------
# Routing-structure build (shared graph + rustworkx PyGraph + KDTree).
# ---------------------------------------------------------------------


def _routing_structures(
    sentinel_feature: Any,
) -> tuple[Any, Any, Any, dict[Any, int], _EdgeIndex]:
    """``(tables, rx_graph, kdtree, nid_to_idx, edge_index)`` for the network.

    ``_build_rx_network_tables`` does not return a node-coordinate array — nobody
    consumed it, and ``kdtree.data`` already exposes the same coordinates.

    The KDTree snaps ORIGINS (sample points, which sit on the network); the edge index
    snaps DESTINATIONS to their nearest edge so the walk along the street to the door can
    be charged (see ``_batch_nearest_distance``).

    Canonical tables are memoized at artifact-content level. No OSMnx graph or
    NetworkX dictionaries are built. The rustworkx graph, KDTree, and edge
    STRtree are constructed once in the shared routing-prep cache.
    """
    from ghsci.spatial.network_io import load_network_tables_from_feature

    tables = load_network_tables_from_feature(sentinel_feature)
    rx_graph, kdtree, nid_to_idx = _build_rx_network_tables(tables)
    edge_index = _build_edge_index_tables(tables, nid_to_idx)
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


@dataclass(frozen=True)
class _SharedRoutingPrep:
    """The immutable, expensive prep every routing producer shares: the
    rustworkx TEMPLATE graph (never routed on directly — each producer takes a
    native ``copy()`` so the multi-source super-source mutation in
    ``_batch_nearest_distance`` stays private), the KDTree, the node-id map,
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


# Content-addressed memo mirroring _DENSITY_PER_SAMPLE_CACHE below: ~10
# producers per phase repeat a 103k-point WKB decode + KDTree build + snap +
# endpoint parse (measured 15-22 s accumulated per producer pair on Turin).
# Key = (network artifact sha, sample-point lineage digest) — the digest, not
# the artifact alone, so a scenario overlay that rewrites sample points can
# never be served another overlay's snap.
_ROUTING_PREP_CACHE: dict[tuple[str, str], _SharedRoutingPrep] = {}
_ROUTING_PREP_CACHE_MAX = 4
_ROUTING_PREP_LOCK = threading.Lock()


def _sample_lineage_digest(sample_point_rows: Any) -> str:
    """Cheap identity of the resolved sample-point set: (id, ingestion_run_id)
    per row in query order (~10 ms at 103k rows, vs ~seconds of decode+snap)."""
    digest = hashlib.sha256()
    for feat in sample_point_rows:
        if getattr(feat, "type_slug", None) != "sample_point":
            continue
        digest.update(str(feat.id).encode())
        digest.update(str(feat.ingestion_run_id).encode())
    return digest.hexdigest()


def _shared_routing_prep(
    sentinel: Any, network: Any, sample_point_rows: Any
) -> _SharedRoutingPrep | None:
    """Build-or-reuse the shared prep. The cold build runs under the lock (the
    sibling producers block briefly, then all hit); ``None`` (empty network /
    no sample points) is never cached — it is cheap to re-derive and must not
    mask a later legitimate build."""
    from ghsci.indicators._input_cache import FrozenDict

    key = (
        str(sentinel.attributes_json.get("artifact_sha256", "")),
        _sample_lineage_digest(sample_point_rows),
    )
    with _ROUTING_PREP_LOCK:
        cached = _ROUTING_PREP_CACHE.get(key)
        if cached is not None:
            return cached
        rx_template, kdtree, nid_to_idx = _build_rx_network_tables(network)
        if kdtree is None:
            return None
        sample_points = _load_sample_points(sample_point_rows)
        if not sample_points:
            return None
        prep = _SharedRoutingPrep(
            rx_template=rx_template,
            kdtree=kdtree,
            # FrozenDict, not MappingProxyType: shared payloads must stay
            # real dicts for any isinstance(..., dict) consumer while still
            # refusing mutation (see _input_cache.FrozenDict).
            nid_to_idx=FrozenDict(nid_to_idx),
            edge_index=_build_edge_index_tables(network, nid_to_idx),
            sp_node_ids=tuple(_map_sample_points_to_nodes(kdtree, sample_points)),
            sp_endpoints=FrozenDict(
                _load_sample_point_endpoints(sample_point_rows, nid_to_idx)
            ),
            net_crs=_network_crs(network),
        )
        if len(_ROUTING_PREP_CACHE) >= _ROUTING_PREP_CACHE_MAX:
            _ROUTING_PREP_CACHE.pop(next(iter(_ROUTING_PREP_CACHE)))
        _ROUTING_PREP_CACHE[key] = prep
        return prep


def _network_crs(network: Any) -> str:
    if hasattr(network, "target_crs"):
        return str(network.target_crs)
    from ghsci.spatial.network_io import network_crs as _net_crs

    return _net_crs(network)


def _prepare_routing(inputs: dict[str, Any]) -> _RoutingCtx | None:
    """Shared kernel prologue for both the distance and density producers:
    locate the ``network`` sentinel, reuse (or build once) the shared routing
    prep, and hand this producer a private rustworkx copy. Returns ``None``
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
        network = load_network_tables_from_feature(sentinel)
        shared = _shared_routing_prep(sentinel, network, inputs["sample_points"])
        if shared is None:
            return None
        return _RoutingCtx(
            sentinel=sentinel,
            network=network,
            # Native structure copy (payload dicts shared read-only): the
            # producer's super-source add/remove mutates only its own copy.
            rx_graph=shared.rx_template.copy(),
            kdtree=shared.kdtree,
            edge_index=shared.edge_index,
            sp_node_ids=list(shared.sp_node_ids),
            sp_endpoints=shared.sp_endpoints,
            net_crs=shared.net_crs,
        )


def _load_sample_points(
    sample_point_rows: list[Any],
) -> list[tuple[Any, shapely.geometry.Point]]:
    """``[(sample_point_id, Point), …]`` from the resolved ``sample_point``
    feature rows. The points are already in the network's metric CRS (per the
    SamplePointLoader contract — see the sample_point CRS gotcha in CLAUDE.md),
    so they need no reprojection before the KDTree snap."""
    out: list[tuple[Any, shapely.geometry.Point]] = []
    for feat in sample_point_rows:
        if feat.type_slug != "sample_point":
            continue
        geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        out.append((feat.id, cast(shapely.geometry.Point, geom)))
    return out


def _map_sample_points_to_nodes(
    kdtree: Any, sample_points: list[tuple[Any, shapely.geometry.Point]]
) -> list[tuple[Any, int]]:
    """Snap each sample point to its nearest node; preserve input order so
    distance emission can zip-iterate."""
    idxs = _snap_points_to_nodes(kdtree, [pt for _, pt in sample_points])
    # ``idxs`` is always ``len(sample_points)`` — it's snapped from those same
    # points — so ``strict=True`` is an invariant guard, not a behavioural change.
    return [(sp_id, idx) for (sp_id, _pt), idx in zip(sample_points, idxs, strict=True)]


def _load_sample_point_endpoints(
    sample_point_rows: list[Any], nid_to_idx: dict[Any, int]
) -> dict[Any, _SPEndpoints]:
    """``{sample_point_id: _SPEndpoints}`` from the ``n1``/``n2``/``*_distance``
    keys SamplePointLoader stores in ``attributes_json`` (street-sample-points
    origin model). Sample points without those keys (e.g. the ``grid`` origin
    model) get no entry — the two-node path falls back to the nearest-node snap
    for them. The stored node ids are strings (``str(osmid)``); ``nid_to_idx`` is
    keyed by the graph's native node id, so we match on string form."""
    idx_by_str = {str(nid): idx for nid, idx in nid_to_idx.items()}
    out: dict[Any, _SPEndpoints] = {}
    for feat in sample_point_rows:
        if feat.type_slug != "sample_point":
            continue
        attrs = getattr(feat, "attributes_json", None) or {}
        if "n1" not in attrs or "n2" not in attrs:
            continue
        out[feat.id] = _SPEndpoints(
            n1_idx=idx_by_str.get(str(attrs["n1"])),
            n2_idx=idx_by_str.get(str(attrs["n2"])),
            n1_distance=float(attrs.get("n1_distance", 0.0)),
            n2_distance=float(attrs.get("n2_distance", 0.0)),
        )
    return out


#: Spacing of pseudo entry points along a polygon destination's boundary —
#: the published GHSCI methodology (legacy v0 ``_06``: "Generate a point every
#: 20m along a park outlines", ``ST_LineInterpolatePoint`` over the exterior
#: ring). Access to a park is access to its EDGE, not its centroid: a
#: centroid/representative-point collapse overstates distances in proportion
#: to park size (measured on Las Palmas: large-park access 0.38× legacy).
_POLYGON_ENTRY_INTERVAL_M = 20.0

#: A polygon entry point further than this from any street is not a usable entrance.
#: Legacy's open-space gate (``_06``: ``ST_DWithin(n.geom, l.geom, 30)``, whence the
#: ``aos_public_*_nodes_30m_line`` table names). Without it, a boundary point in the middle
#: of a ravine still snaps to *some* edge and lets the park be "reached" from there.
_POLYGON_ENTRY_NETWORK_GATE_M = 30.0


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
    must be metres; the stored open_space polygons are geographic 4326)."""
    for feat in destination_rows:
        if feat.type_slug != dest.type_slug:
            continue
        if not _matches_predicate(feat, dest):
            continue
        geom = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        if geom.geom_type == "Point":
            yield _reproject(geom, src_crs=src_crs, dst_crs=network_crs)
            continue
        metric_geom = _reproject(geom, src_crs=src_crs, dst_crs=network_crs)
        yield from _points_near_network(
            edge_index,
            list(_polygon_entry_points(metric_geom)),
            _POLYGON_ENTRY_NETWORK_GATE_M,
        )


def _matches_predicate(feat: Any, dest: _DestSpec) -> bool:
    """Apply the destination spec's predicate against ``attributes_json``."""
    attrs = getattr(feat, "attributes_json", {}) or {}
    if dest.predicate_kind == "all":
        return True
    if dest.predicate_kind == "category":
        return attrs.get("category_id") == dest.criterion
    if dest.predicate_kind == "area_ha_ge":
        try:
            area = float(attrs.get("area_ha", 0))
            return area >= float(dest.criterion)
        except (TypeError, ValueError):
            return False
    if dest.predicate_kind == "headway_le":
        hw = attrs.get("headway_min")
        if hw is None:
            return False
        try:
            return float(hw) <= float(dest.criterion)
        except (TypeError, ValueError):
            return False
    raise ValueError(f"unknown predicate_kind {dest.predicate_kind!r}")


# ---------------------------------------------------------------------
# Distance producers (8 × scalar ``direct`` indicators).
# ---------------------------------------------------------------------


def _distance_kernel(
    inputs: dict[str, Any], params: DistanceProducerParams, dest: _DestSpec
) -> Iterable[IndicatorResultRow]:
    """Shared body for every distance producer: load the shared routing graph,
    snap sample points, run that category's multi-source Dijkstra, yield one
    numeric (or null) ``IndicatorResultRow`` per sample point."""
    ctx = _prepare_routing(inputs)
    if ctx is None:
        return

    destinations = list(
        _filter_destinations(
            inputs["destinations"],
            dest,
            _CURATED_CRS,
            ctx.net_crs,
            edge_index=ctx.edge_index,
        )
    )
    if not destinations:
        # No destinations of this category in the AOI (e.g. a no-GTFS project
        # has no pt_stop features) → null on every sample point.
        for sp_id, _node_id in ctx.sp_node_ids:
            yield _null_row(sp_id, reason="no_destination_in_aoi")
        return

    distances = _batch_nearest_distance(
        rx_graph=ctx.rx_graph,
        edge_index=ctx.edge_index,
        destinations=destinations,
        max_distance_m=params.accessibility_distance_m,
    )
    two_node = params.sample_point_snap == "two_node_interpolation"
    for sp_id, node_id in ctx.sp_node_ids:
        # Two-node interpolation uses the sample point's stored edge endpoints +
        # along-edge offsets (legacy v0); the nearest-node snap uses the single
        # snapped node. A two-node SP missing endpoint metadata (e.g. grid
        # origins) falls back to the snapped node.
        endpoints = ctx.sp_endpoints.get(sp_id) if two_node else None
        if endpoints is not None:
            d = _interpolate_distance(endpoints, distances)
        else:
            d = distances.get(node_id)
        if d is None or math.isinf(d):
            # A destination exists in the AOI but none is reachable from this
            # sample point within the search radius.
            yield _null_row(sp_id, reason="beyond_max_distance")
        else:
            yield IndicatorResultRow(
                feature_id=sp_id,
                value=float(d),
                quality_flag="ok",
                lineage_json={
                    "category": dest.criterion or dest.predicate_kind,
                    "max_distance_m": params.accessibility_distance_m,
                    "snap": params.sample_point_snap,
                },
            )


def _null_row(sp_id: Any, *, reason: str) -> IndicatorResultRow:
    """Null metric for a sample point with no reachable destination. The
    downstream ``projection='values'`` path filters NULLs, so the scorer lands
    at "no access" — matching the legacy loader's null observation. ``reason``
    distinguishes ``no_destination_in_aoi`` (category absent everywhere) from
    ``beyond_max_distance`` (present but unreachable from this point)."""
    return IndicatorResultRow(
        feature_id=sp_id,
        value=None,
        quality_flag="null",
        lineage_json={"reason": reason},
    )


def _build_distance(dest: _DestSpec) -> tuple[dict[str, Any], KernelBody]:
    """The ``indicator(...)`` kwargs + the per-destination kernel body for one
    distance producer. The body closes over ``dest`` (each row routes to a
    different destination category); the per-slug importable-attribute install
    is handled by ``register_from_table``."""

    def body(
        ctx: IndicatorContext,
        inputs: dict[str, Any],
        params: Any,
    ) -> Iterable[IndicatorResultRow]:
        return _distance_kernel(inputs, params, dest)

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
        value_type="numeric",
        unit="m",
        valid_min=0.0,
        aggregation_method="mean",
        inputs={
            "network": FeatureInput(feature_type_slug="network"),
            "sample_points": FeatureInput(
                feature_type_slug="sample_point", projection="spatial"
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


def _intersection_points(
    *,
    rx_graph: Any,
    kdtree: Any,
    intersection_count_tolerance_m: float | None,
    graph: Any,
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

    Pure function of ``(rx_graph, kdtree, tol, graph)``; shared by the density
    producer (``_build_density_node_attrs``) and the ``intersection_count`` /
    ``intersections_per_sqkm`` region covariates so all three match the
    published reference."""
    import numpy as np

    if (
        intersection_count_tolerance_m is not None
        and graph is not None
        and hasattr(graph, "nodes")
        and hasattr(graph, "target_crs")
    ):
        import geopandas as gpd

        eligible = graph.nodes.loc[graph.nodes["street_count"] > 1]
        if len(eligible) == 0:
            return np.empty((0, 2), dtype=np.float64)
        points = gpd.GeoSeries(
            gpd.points_from_xy(eligible["x"], eligible["y"]),
            crs=graph.target_crs,
        )
        merged = points.buffer(float(intersection_count_tolerance_m)).union_all()
        polygons = list(merged.geoms) if hasattr(merged, "geoms") else [merged]
        return np.asarray(
            [(polygon.centroid.x, polygon.centroid.y) for polygon in polygons],
            dtype=np.float64,
        ).reshape(-1, 2)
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
    i.geom)`` per-cell count."""
    intersection_pts = _intersection_points(
        rx_graph=rx_graph,
        kdtree=kdtree,
        intersection_count_tolerance_m=intersection_count_tolerance_m,
        graph=graph,
    )

    node_to_cells: dict[int, list[Any]] = {}
    cell_pop_per_sqkm: dict[Any, float] = {}
    cell_int_per_sqkm: dict[Any, float] = {}

    if not cell_pop:
        return (
            node_to_cells,
            cell_pop_per_sqkm,
            cell_int_per_sqkm,
        )

    from shapely.strtree import STRtree

    node_indices = list(rx_graph.node_indices())
    node_points = [shapely.geometry.Point(*kdtree.data[idx]) for idx in node_indices]
    node_tree = STRtree(node_points)
    intersection_geoms = [shapely.geometry.Point(x, y) for x, y in intersection_pts]
    intersection_tree = STRtree(intersection_geoms)

    for feat in grid_cells:
        if getattr(feat, "type_slug", None) != "grid_cell":
            continue
        cell_id = feat.id
        pop = cell_pop.get(cell_id)
        if pop is None:
            continue
        polygon = shapely.wkb.loads(bytes.fromhex(feat.geometry_wkb_hex))
        polygon = _reproject(polygon, src_crs=grid_cells_crs, dst_crs=network_crs)
        candidate_idxs = node_tree.query(polygon, predicate="intersects")
        in_cell_node_idxs = [
            node_indices[int(ci)]
            for ci in candidate_idxs
            if polygon.covers(node_points[int(ci)])
        ]
        attrs = getattr(feat, "attributes_json", None) or {}
        area_km2 = attrs.get("area_km2")
        if area_km2 and area_km2 > 0:
            cell_pop_per_sqkm[cell_id] = pop / area_km2
            # Count intersection POINTS in the cell (legacy ST_Contains —
            # boundary-exclusive, so a shared-boundary centroid is not
            # double-counted), not nodes flagged by snapping.
            in_cell_int_count = len(
                intersection_tree.query(polygon, predicate="contains")
            )
            cell_int_per_sqkm[cell_id] = in_cell_int_count / area_km2
        if not in_cell_node_idxs:
            continue
        for nidx in in_cell_node_idxs:
            # Legacy v0 assigns each node exactly ONE grid_id (a single spatial
            # join). Grid cells tessellate, so a node lands in two cells only on a
            # shared boundary (``covers`` is boundary-inclusive); first cell in
            # iteration order wins, deterministic across re-applies — keeping the
            # list single-valued avoids double-counting boundary nodes in the
            # ``unique_cell_mean`` ``touched`` average.
            if int(nidx) not in node_to_cells:
                node_to_cells[int(nidx)] = [cell_id]

    return (
        node_to_cells,
        cell_pop_per_sqkm,
        cell_int_per_sqkm,
    )


# Per-sample density values, computed ONCE for both producers. The population
# and intersection densities share the network artifact, grid cells, population,
# intersection tolerance, and buffer — so computing them together and
# memoizing the result means the per-sample buffer Dijkstra runs once *total*
# across the two density producers (matching the former single-pass loader)
# rather than once per producer. Bounded content-addressed memo mirroring
# the table/routing caches (``lru_cache`` can't be used here — the inputs
# are unhashable); the cache only needs to span the sibling producers of one
# compute run.
_DensityPerSample = dict[Any, tuple[float, float]]
_DENSITY_PER_SAMPLE_CACHE: dict[
    tuple[str, float, str, str, str], _DensityPerSample
] = {}
_DENSITY_PER_SAMPLE_CACHE_MAX = 4
# The two density producers can run CONCURRENTLY under the parallel indicator
# dispatcher; without the lock both would miss the cold cache and each run the
# full per-node buffer Dijkstra (the single most expensive kernel section) in
# duplicate. First caller computes under the lock, the sibling then hits the
# cache. Reentrancy is not needed (the body never re-enters the memo).
_DENSITY_PER_SAMPLE_LOCK = threading.Lock()


def _density_per_sample(
    ctx: _RoutingCtx,
    *,
    grid_cells: list[Any],
    cell_pop: dict[Any, float],
    params: DensityProducerParams,
) -> _DensityPerSample:
    """``{sample_point_id: (pop_density, intersection_density)}`` — both metrics
    in a single pass, memoized (thread-safely) so the two density producers share
    it. The network artifact pins the sample-point set (they're derived from it),
    so the key need not enumerate sample points."""
    # Content-address the population by sha256 (not ``hash()`` — that is
    # PYTHONHASHSEED-randomised and collision-prone as a key element). Within a
    # run ``artifact_sha256`` already pins the inputs; the cell_pop signature
    # future-proofs the memo against a same-network-different-population call
    # (e.g. a scenario overlay) reusing a stale result.
    cell_pop_sig = hashlib.sha256(
        repr(sorted((str(k), v) for k, v in cell_pop.items())).encode("utf-8")
    ).hexdigest()
    key = (
        str(ctx.sentinel.attributes_json.get("artifact_sha256", "")),
        params.density_buffer_m,
        repr(params.intersection_count_tolerance_m),
        params.sample_point_snap,
        cell_pop_sig,
    )
    from ghsci.performance import task_performance_phase

    # Split lock queueing from compute so telemetry shows the sibling producer
    # as waiting, not computing (it blocks here while the first caller runs the
    # cold body, then hits the memo).
    with task_performance_phase("kernel.density_wait"):
        _DENSITY_PER_SAMPLE_LOCK.acquire()
    try:
        cached = _DENSITY_PER_SAMPLE_CACHE.get(key)
        if cached is not None:
            return cached
        with task_performance_phase("kernel.density_compute"):
            return _compute_density_per_sample(
                ctx, key=key, grid_cells=grid_cells, cell_pop=cell_pop, params=params
            )
    finally:
        _DENSITY_PER_SAMPLE_LOCK.release()


def _compute_density_per_sample(
    ctx: _RoutingCtx,
    *,
    key: tuple[str, float, str, str, str],
    grid_cells: list[Any],
    cell_pop: dict[Any, float],
    params: DensityProducerParams,
) -> _DensityPerSample:
    """Cold-cache body of :func:`_density_per_sample` — runs under
    ``_DENSITY_PER_SAMPLE_LOCK`` and stores its result under ``key``."""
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
    )

    buffer_m = params.density_buffer_m

    two_node = params.sample_point_snap == "two_node_interpolation"

    # Many sample points snap to the same network node — run the bounded buffer
    # Dijkstra once per *distinct* node, not once per sample point. The two-node
    # path needs each endpoint's per-node density, so both density and reach are
    # memoized per node.
    #
    # The distinct nodes are known before any of them is needed, so they go to
    # ``_reachable_nodes_batch`` in ONE call rather than one search at a time:
    # the per-search cost is dominated by Python callbacks that a batched native
    # search does not pay at all (8.9x on a Las-Palmas-scale network — see that
    # function). Collecting them here is what unlocks it; one source per call is
    # only 1.6x.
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

    reach_by_node: dict[int, set[int]] = _reachable_nodes_batch(
        ctx.rx_graph, sorted(nodes_to_reach), buffer_m
    )
    density_by_node: dict[int, tuple[float, float]] = {}

    def _reach(source_node: int) -> set[int]:
        cached_reach = reach_by_node.get(source_node)
        if cached_reach is None:
            # Not prefetched: a two-node sample point whose interpolation came
            # back None falls back to its snapped node, which the prefetch does
            # not enumerate. Rare, so a single-source search is right — and this
            # keeps the batch an optimisation rather than a correctness
            # precondition.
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
        if touched:
            pop_val = sum(cell_pop_per_sqkm.get(c, 0.0) for c in touched) / len(touched)
            int_val = sum(cell_int_per_sqkm.get(c, 0.0) for c in touched) / len(touched)
        else:
            pop_val = 0.0
            int_val = 0.0
        result = (pop_val, int_val)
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

    if len(_DENSITY_PER_SAMPLE_CACHE) >= _DENSITY_PER_SAMPLE_CACHE_MAX:
        # Bounded eviction — drop the oldest entry (insertion-ordered dict).
        _DENSITY_PER_SAMPLE_CACHE.pop(next(iter(_DENSITY_PER_SAMPLE_CACHE)))
    _DENSITY_PER_SAMPLE_CACHE[key] = out
    return out


def _density_kernel(
    inputs: dict[str, Any],
    params: DensityProducerParams,
    attribute_kind: str,
) -> Iterable[IndicatorResultRow]:
    """Per-sample-point neighbourhood density (population or intersection) within
    ``density_buffer_m`` network distance. Both densities are computed together
    by ``_density_per_sample`` (memoized — the second producer reuses the first's
    single pass); ``attribute_kind`` selects which to emit."""
    ctx = _prepare_routing(inputs)
    if ctx is None:
        return
    per_sample = _density_per_sample(
        ctx,
        grid_cells=inputs["grid_cells"],
        cell_pop=inputs["pop"],
        params=params,
    )
    idx = 0 if attribute_kind == "population" else 1
    for sp_id, values in per_sample.items():
        yield IndicatorResultRow(
            feature_id=sp_id,
            value=float(values[idx]),
            quality_flag="ok",
            lineage_json={
                "buffer_m": params.density_buffer_m,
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
    ) -> Iterable[IndicatorResultRow]:
        return _density_kernel(inputs, params, attribute_kind)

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
        value_type="numeric",
        unit=unit,
        valid_min=0.0,
        aggregation_method="mean",
        inputs={
            "network": FeatureInput(feature_type_slug="network"),
            "sample_points": FeatureInput(
                feature_type_slug="sample_point", projection="spatial"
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
