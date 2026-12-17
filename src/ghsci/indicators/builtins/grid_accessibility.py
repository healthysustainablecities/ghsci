"""Population-independent accessibility on the canonical analysis grid.

The grid cell is the durable spatial support.  Origins are derived from cell
geometry in memory for each mode-specific network run; they are not persisted
as features and are never filtered by population.  Population enters only in
the regional rollups declared in :mod:`ghsci.indicators.builtins._rollups`.

Pedestrian street samples remain a separate support for the published
walkability methodology.  Both supports reuse the same graph, edge index,
destination preparation, and bounded multi-source shortest-path engine.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Self

import shapely
from pydantic import PositiveFloat, model_validator

from ghsci._abort import raise_if_aborted
from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators.builtins._accessibility_config import (
    _CURATED_CRS,
    SAMPLE_POINT_KEYS,
)
from ghsci.indicators.builtins._accessibility_core import (
    NetworkLocation,
    connect_points_to_network,
    distance_from_network_location,
)
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import (
    binary_access_score,
    element_wise_max,
    soft_threshold_score,
)
from ghsci.indicators.builtins._params import AccessScoreParams, GridDistanceParams
from ghsci.indicators.builtins._spatial_ops import (
    analysis_region_geometry,
    network_sentinel,
)
from ghsci.indicators.builtins.access_scores import score_array
from ghsci.indicators.builtins.accessibility import (
    _entry_model_all_fallback,
    _entry_model_lineage,
    _prepare_routing,
    _sample_distances,
    destination_flag_input,
    destination_rows,
    nearest_destination_field,
    shared_network_routing,
)
from ghsci.indicators.builtins.destinations import (
    ROUTED,
    Destination,
    grid_access_slug,
    grid_distance_slug,
    score_slug,
)
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    IndicatorResultRow,
)
from ghsci.spatial.geo import reproject_many
from ghsci.storage.interfaces.feature import PointFeatures
from ghsci.storage.interfaces.observation import QualityFlag


class GridAccessibilityParams(AccessScoreParams):
    """Routing and scoring parameters for one fused grid computation.

    Known naming limitation: the published slugs hardcode ``500m``
    (``pct_access_500m_*``) while ``threshold_m`` is overridable — a project
    that overrides the threshold still publishes under the 500 m name. Slugs
    are stable identifiers pinned across stored results, baselines and the
    portal, so the name does not follow the parameter; the catalog
    description and the project's override record carry the truth.
    """

    accessibility_distance_m: PositiveFloat = 1500.0
    """Bounded shortest-path radius. Must cover the scoring threshold.

    Binary scores are exact at the threshold. A soft score's low-probability
    tail beyond this explicit computational horizon is classified as no
    access, so deployments should choose a horizon appropriate to the slope.
    """

    @model_validator(mode="after")
    def _search_covers_threshold(self) -> Self:
        if self.accessibility_distance_m < self.threshold_m:
            raise ValueError(
                "accessibility_distance_m must be greater than or equal to threshold_m"
            )
        return self


@dataclass(frozen=True)
class _GridRoutingContext:
    rx_graph: Any
    edge_index: Any
    origins: tuple[tuple[Any, NetworkLocation], ...]
    network_crs: str
    origin_support: str = "representative_point"
    """Which spatial support the origins are: ``representative_point`` (one
    ``point_on_surface`` per cell — the v0 fast mode) or ``street_samples``
    (every on-network sample point, aggregated to its covering cell)."""
    cell_ids: tuple[Any, ...] = ()
    """Cells to emit, in output order. Only used by ``street_samples``, where
    many origins map to one cell and cells with no origin still emit a row."""
    origin_cell_index: tuple[int, ...] = ()
    """Position in ``cell_ids`` of each origin's covering cell."""
    network_key: str = ""
    """The network artifact's content hash: the identity under which a
    destination category's field is shared with the sample-point producers."""


def _derive_street_origins(
    sample_points: PointFeatures | list[Any],
    grid_cells: list[Any],
    region_rows: list[Any],
    *,
    network_crs: str,
) -> tuple[tuple[Any, ...], tuple[int, ...], tuple[Any, ...]] | None:
    """``(cell_ids, origin_cell_index, origin_points)`` for the all-origins
    support, or ``None`` when the project has no usable sample points.

    Origins are the persisted street sample points: population-independent, on
    the network by construction, at the loader's fixed spacing. Each is mapped
    to the cell that covers it, so a cell's score is a mean over the sampled
    length of its own streets rather than a reading at one representative
    point. Cells with no sample point are still emitted (the caller scores them
    ``no_on_network_origins``), so the published cell set never changes with
    the support."""
    cells = [cell for cell in grid_cells if cell.type_slug == "grid_cell"]
    if not cells or not isinstance(sample_points, PointFeatures) or not sample_points:
        return None
    analysis_region = analysis_region_geometry(region_rows)
    if analysis_region is None:
        return None

    cell_geoms = shapely.from_wkb(
        [bytes.fromhex(cell.geometry_wkb_hex) for cell in cells]
    )
    keep = ~shapely.is_empty(_overlay_with_region(cell_geoms, analysis_region))
    if not bool(keep.any()):
        return None
    cell_ids = tuple(
        cell.id for cell, wanted in zip(cells, keep, strict=True) if wanted
    )
    kept_geoms = cell_geoms[keep]

    # Sample points are stored in the NETWORK's metric CRS (SamplePointLoader
    # contract); the cells are canonical 4326, so the containment test runs in
    # the cells' CRS and the routing points are reprojected after it.
    origin_geoms = shapely.points(sample_points.x, sample_points.y)
    origins_curated = reproject_many(
        origin_geoms, src_crs=network_crs, dst_crs=_CURATED_CRS
    )
    covering = _covering_cell_index(origins_curated, kept_geoms)
    inside = covering >= 0
    if not bool(inside.any()):
        return None
    return (
        cell_ids,
        tuple(int(i) for i in covering[inside]),
        tuple(origin_geoms[inside]),
    )


def _overlay_with_region(geometries: Any, region: Any) -> Any:
    """``shapely.intersection(geometries, region)``, value for value, without
    overlaying every geometry with the whole region.

    An overlay cannot use a prepared geometry, so GEOS walks the entire region
    for every call: 195,992 London cells against the 12,919-vertex Greater
    London boundary took 48.8 s (243 us per cell), although only 3,120 of them
    cross that boundary. A prepared predicate classifies the whole grid in
    0.13 s, and only the crossing cells still need the region overlay.

    A cell the region contains properly is overlaid with its own bounding box
    rather than returned as it is. The overlay's output ring is what
    ``point_on_surface`` reads, and handing back the input cell moved 5,039
    London origins by ~1e-16 degrees; the bounding-box overlay reproduces the
    region overlay exactly (all 160,824 London origins, and the Turin and Las
    Palmas grids). "Properly" matters: a region boundary that merely touches a
    cell can add a vertex to the overlay's ring, so those cells take the region
    overlay too.

    Cells that miss the region come back as an empty polygon, which is all the
    callers read of them.
    """
    import numpy as np

    shapely.prepare(region)
    touching = shapely.intersects(region, geometries)
    inside = touching & shapely.contains_properly(region, geometries)
    crossing = touching & ~inside
    overlay = np.full(len(geometries), shapely.Polygon(), dtype=object)
    overlay[inside] = shapely.intersection(
        geometries[inside], shapely.box(*shapely.bounds(geometries[inside]).T)
    )
    overlay[crossing] = shapely.intersection(geometries[crossing], region)
    return overlay


def _covering_cell_index(points: Any, cell_geoms: Any) -> Any:
    """For each point, the LOWEST index of a cell covering it, ``-1`` when
    none does — the same contract (and STRtree prefilter + ``covers`` verify)
    the sample-point loader's containment kernel uses."""
    import numpy as np

    out = np.full(len(points), -1, dtype=np.int64)
    if len(cell_geoms) == 0 or len(points) == 0:
        return out
    tree = shapely.STRtree(cell_geoms)
    # ``covered_by``, not ``within``: shapely applies the predicate as
    # ``input.predicate(tree_geometry)``, and ``within`` excludes a point lying
    # ON a cell boundary — the exact rejection that once dropped ~30 % of
    # points at 30 m spacing (see the loader's containment kernel). Returns
    # ``(input_indices, tree_indices)`` — points, then cells.
    point_idx, cell_idx = tree.query(points, predicate="covered_by")
    if point_idx.size == 0:
        return out
    # Lowest cell index wins for a point on a shared boundary, so a re-run
    # resolves it identically regardless of tree ordering.
    order = np.lexsort((cell_idx, point_idx))
    points_sorted = point_idx[order]
    cells_sorted = cell_idx[order]
    first = np.concatenate([[True], points_sorted[1:] != points_sorted[:-1]])
    out[points_sorted[first]] = cells_sorted[first]
    return out


def _derive_grid_origins(
    grid_cells: list[Any],
    region_rows: list[Any],
    *,
    network_crs: str,
) -> tuple[tuple[Any, Any], ...]:
    """Derive one deterministic, interior origin per grid cell in memory."""
    cells = [cell for cell in grid_cells if cell.type_slug == "grid_cell"]
    if not cells:
        return ()
    geometries = shapely.from_wkb(
        [bytes.fromhex(cell.geometry_wkb_hex) for cell in cells]
    )
    analysis_region = analysis_region_geometry(region_rows)
    if analysis_region is None:
        return ()
    support = _overlay_with_region(geometries, analysis_region)
    valid = ~shapely.is_empty(support)
    if not bool(valid.any()):
        return ()
    # ``point_on_surface`` is deterministic and stays inside clipped boundary
    # cells, unlike the centroid of a concave AOI intersection.
    origin_points = shapely.point_on_surface(support[valid])
    projected = reproject_many(origin_points, src_crs=_CURATED_CRS, dst_crs=network_crs)
    ids = (cell.id for cell, keep in zip(cells, valid, strict=True) if keep)
    return tuple(zip(ids, projected, strict=True))


def _prepare_grid_routing(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    *,
    origin_support: Literal["methodology", "representative"] = "methodology",
) -> _GridRoutingContext | None:
    """The routing graph and the grid's origins. ``"methodology"`` takes the
    methodology's support (street samples under ``all_origin_grid``);
    ``"representative"`` always one point per cell, which the walking distance per
    cell reads under every methodology."""
    from ghsci.spatial.network_io import load_network_tables_from_feature

    sentinel = network_sentinel(inputs)
    if sentinel is None:
        return None
    network = load_network_tables_from_feature(sentinel, ctx.shared_artifacts)
    routing = shared_network_routing(
        sentinel,
        network,
        ctx.shared_artifacts,
        self_loops=bool(getattr(ctx.methodology, "snap_to_self_loops", False)),
    )
    if routing is None:
        return None

    all_origin = origin_support == "methodology" and bool(
        getattr(ctx.methodology, "all_origin_grid", False)
    )
    street = (
        _derive_street_origins(
            inputs.get("sample_points") or [],
            inputs["grid_cells"],
            inputs["regions"],
            network_crs=routing.net_crs,
        )
        if all_origin
        else None
    )

    def compute_origins() -> tuple[tuple[Any, NetworkLocation], ...]:
        if street is not None:
            _cell_ids, _cell_index, origin_points = street
            locations = connect_points_to_network(
                routing.edge_index, list(origin_points), ctx.methodology
            )
            return tuple((None, location) for location in locations)
        point_rows = _derive_grid_origins(
            inputs["grid_cells"],
            inputs["regions"],
            network_crs=routing.net_crs,
        )
        if not point_rows:
            return ()
        locations = connect_points_to_network(
            routing.edge_index,
            [point for _feature_id, point in point_rows],
            ctx.methodology,
        )
        return tuple(
            (feature_id, location)
            for (feature_id, _point), location in zip(
                point_rows, locations, strict=True
            )
        )

    support = "street_samples" if street is not None else "representative_point"
    if ctx.shared_artifacts is None:
        origins = compute_origins()
    else:
        # Keyed by the support resolved, so the score's street samples and the
        # distance's representative points of one v1 run are two entries, and a
        # representative support is one entry whichever producer asks.
        origins = ctx.shared_artifacts.get_or_compute(
            "grid_network_origins",
            (
                str(sentinel.attributes_json.get("artifact_sha256", "")),
                id(inputs["grid_cells"]),
                id(inputs["regions"]),
                id(inputs.get("sample_points")) if street is not None else None,
                ctx.methodology.version,
                support,
            ),
            compute_origins,
        )
    if not origins:
        return None
    return _GridRoutingContext(
        rx_graph=routing.rx_template,
        edge_index=routing.edge_index,
        origins=origins,
        origin_support=support,
        cell_ids=(street[0] if street is not None else ()),
        origin_cell_index=(street[1] if street is not None else ()),
        network_crs=routing.net_crs,
        network_key=str(sentinel.attributes_json.get("artifact_sha256", "")),
    )


def _score(distance_m: float | None, params: GridAccessibilityParams) -> float:
    if params.scoring == "binary":
        return 100.0 * binary_access_score(distance_m, threshold_m=params.threshold_m)
    return 100.0 * soft_threshold_score(
        distance_m,
        threshold_m=params.threshold_m,
        slope=params.slope,
    )


def _sample_point_rows(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: GridAccessibilityParams,
    dest: Destination,
) -> Iterable[IndicatorResultRow]:
    """Legacy GHSCI's grid access (``_12_aggregation``): the mean of the access scores
    of the sample points in each cell, times 100, over the cells that hold at least one.

    The scores are the sample-point scores themselves: the same shared routing prep,
    the same destination field, the same two-node distance and the same
    :func:`score_array`, so a cell's value is the mean of the stored
    ``sp_access_<key>_score`` of its points, not a second measurement. A point belongs
    to the first cell that covers it, as the sample-point loader assigns it. The mean is
    taken first and scaled after (``mean * 100``: legacy's order, which differs from
    summing 100s in the last bit).

    Under ``absent_category_score = "nan"`` a category that no sample point reaches has
    no value in any cell (legacy's all-NaN score column and its NaN means); otherwise
    those cells score 0."""
    import numpy as np

    prep = _prepare_routing(inputs, ctx.shared_artifacts, policy=ctx.methodology)
    cells = [c for c in inputs["grid_cells"] if c.type_slug == "grid_cell"]
    sample_points = inputs.get("sample_points")
    if prep is None or not cells or not isinstance(sample_points, PointFeatures):
        return
    points = shapely.points(sample_points.x, sample_points.y)
    covering = _covering_cell_index(
        reproject_many(points, src_crs=prep.net_crs, dst_crs=_CURATED_CRS),
        shapely.from_wkb([bytes.fromhex(c.geometry_wkb_hex) for c in cells]),
    )
    if list(prep.samples.ids) != list(sample_points.ids):
        raise ValueError("the routing prep and the sample points disagree on the order")
    inside = covering >= 0
    if not bool(inside.any()):
        return

    field = nearest_destination_field(
        network_key=str(prep.sentinel.attributes_json.get("artifact_sha256", "")),
        rx_graph=prep.rx_graph,
        edge_index=prep.edge_index,
        network_crs=prep.net_crs,
        destination_rows=destination_rows(inputs, dest),
        destination=dest,
        max_distance_m=params.accessibility_distance_m,
        policy=ctx.methodology,
        shared_artifacts=ctx.shared_artifacts,
    )
    distance = (
        _sample_distances(field.distances, prep.samples, two_node=True)
        if field.found
        else np.full(len(points), np.inf)
    )
    in_cell = covering[inside]
    n_cells = len(cells)
    counts = np.bincount(in_cell, minlength=n_cells)
    absent = ctx.methodology.absent_category_score == "nan" and not bool(
        np.isfinite(distance[inside]).any()
    )
    if absent:
        for position in np.flatnonzero(counts).tolist():
            if position % 4096 == 0:
                raise_if_aborted()
            yield IndicatorResultRow(
                feature_id=cells[position].id,
                value=None,
                quality_flag="null",
                lineage_json={
                    "reason": (
                        "category_unreachable_everywhere"
                        if field.found
                        else "no_destination_in_aoi"
                    ),
                    "origin_support": "sample_point_scores",
                },
            )
        return

    sums = np.bincount(
        in_cell, weights=score_array(distance, params)[inside], minlength=n_cells
    )
    stats = field.stats
    quality: QualityFlag = "low_coverage" if _entry_model_all_fallback(stats) else "ok"
    lineage = {
        "destination": dest.key,
        "origin_support": "sample_point_scores",
        "aggregation": "mean_of_sample_point_scores_times_100",
        "max_distance_m": params.accessibility_distance_m,
        **_entry_model_lineage(stats),
    }
    for i, position in enumerate(np.flatnonzero(counts).tolist()):
        if i % 4096 == 0:
            raise_if_aborted()
        yield IndicatorResultRow(
            feature_id=cells[position].id,
            value=float(sums[position] / counts[position] * 100.0),
            quality_flag=quality,
            lineage_json={**lineage, "origins": int(counts[position])},
        )


def _accessibility_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: GridAccessibilityParams,
    dest: Destination,
) -> Iterable[IndicatorResultRow]:
    if getattr(ctx.methodology, "grid_access_from_sample_points", False):
        yield from _sample_point_rows(ctx, inputs, params, dest)
        return
    routing = _prepare_grid_routing(ctx, inputs)
    if routing is None:
        return
    field = nearest_destination_field(
        network_key=routing.network_key,
        rx_graph=routing.rx_graph,
        edge_index=routing.edge_index,
        network_crs=routing.network_crs,
        destination_rows=destination_rows(inputs, dest),
        destination=dest,
        max_distance_m=params.accessibility_distance_m,
        policy=ctx.methodology,
        shared_artifacts=ctx.shared_artifacts,
    )
    if not field.found:
        if routing.origin_support == "street_samples":
            # Many origins per cell and no feature id on any of them: the rows are the
            # cells', as on the found path. (One row per origin, with the origin's
            # missing id, was refused by the result model: a v1 run crashed.)
            yield from _score_cells_from_origins(
                routing,
                {},
                params,
                dest,
                field.stats,
                reason="no_destination_in_aoi",
            )
            return
        for feature_id, _location in routing.origins:
            yield IndicatorResultRow(
                feature_id=feature_id,
                value=0.0,
                quality_flag="ok",
                lineage_json={"reason": "no_destination_in_aoi"},
            )
        return
    yield from _score_rows(
        routing, field.node_distances(), params, dest, stats=field.stats
    )


def _score_rows(
    routing: _GridRoutingContext,
    node_distances: Mapping[int, float],
    params: GridAccessibilityParams,
    dest: Destination,
    stats: Mapping[str, int] | None = None,
) -> Iterable[IndicatorResultRow]:
    """Score every origin against the finished search — the kernel's tail.

    A separate seam so the abort contract on the sweep is testable without a
    routing context; the Dijkstra itself honours cancellation in its visitor.

    With the all-origins support this delegates to ``_score_cells_from_origins``:
    many origins score independently and are then aggregated to their covering
    cell, so the emitted row set stays one row per cell either way.
    """
    if routing.origin_support == "street_samples":
        yield from _score_cells_from_origins(
            routing, node_distances, params, dest, stats
        )
        return
    for i, (feature_id, location) in enumerate(routing.origins):
        # Keeps the tail responsive on metro-scale origin sets.
        if i % 1024 == 0:
            raise_if_aborted()
        if location.unconnected:
            # v1 snap cap: no defensible walk onto the network from this cell's
            # origin. A measurement that could not be made: no value, never a
            # routed zero (the regional rollups count a zero as residents with no
            # access) and never "no destination".
            yield IndicatorResultRow(
                feature_id=feature_id,
                value=None,
                quality_flag="null",
                lineage_json={
                    "reason": "origin_unconnected",
                    "connector_distance_m": location.connector_distance,
                },
            )
            continue
        distance = distance_from_network_location(location, node_distances)
        if distance is None or math.isinf(distance):
            yield IndicatorResultRow(
                feature_id=feature_id,
                value=0.0,
                quality_flag="ok",
                lineage_json={"reason": "beyond_max_distance"},
            )
            continue
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=_score(float(distance), params),
            quality_flag=("low_coverage" if _entry_model_all_fallback(stats) else "ok"),
            lineage_json={
                "destination": dest.key,
                "origin_support": "grid_cell",
                "origin_location": "aoi_clipped_cell_point_on_surface",
                "connector": "nearest_routable_edge",
                "connector_distance_m": location.connector_distance,
                "max_distance_m": params.accessibility_distance_m,
                **(
                    {"unsnapped_destinations": stats["unsnapped_destinations"]}
                    if stats and stats.get("unsnapped_destinations")
                    else {}
                ),
                **_entry_model_lineage(stats),
            },
        )


def _score_cells_from_origins(
    routing: _GridRoutingContext,
    node_distances: Mapping[int, float],
    params: GridAccessibilityParams,
    dest: Destination,
    stats: Mapping[str, int] | None = None,
    reason: str | None = None,
) -> Iterable[IndicatorResultRow]:
    """Score every street-sample origin, then aggregate to its covering cell.

    A cell's value is the UNWEIGHTED MEAN over its own origins. Those origins
    sit at the loader's fixed spacing along the streets, so that mean IS a
    street-length weighting of the cell's routable space — the explicit
    aggregation rule the review asked for, and the reason population never
    enters here (population weighting belongs to the regional rollups).

    An origin the network could not accept (connector beyond the snap cap) is
    excluded from its cell's mean rather than scored zero: it is a measurement
    the support could not make, not a place without access. A cell left with no
    usable origin has no value, and says why: a zero there was counted by the
    regional rollups as residents without access.
    """
    import numpy as np

    scores = np.zeros(len(routing.cell_ids), dtype=np.float64)
    counts = np.zeros(len(routing.cell_ids), dtype=np.int64)
    unconnected = np.zeros(len(routing.cell_ids), dtype=np.int64)
    for i, ((_ignored, location), cell_position) in enumerate(
        zip(routing.origins, routing.origin_cell_index, strict=True)
    ):
        if i % 1024 == 0:
            raise_if_aborted()
        if location.unconnected:
            unconnected[cell_position] += 1
            continue
        distance = distance_from_network_location(location, node_distances)
        value = (
            0.0
            if distance is None or math.isinf(distance)
            else _score(float(distance), params)
        )
        scores[cell_position] += value
        counts[cell_position] += 1

    entry_lineage = _entry_model_lineage(stats)
    unsnapped = (stats or {}).get("unsnapped_destinations", 0)
    for position, cell_id in enumerate(routing.cell_ids):
        origins_here = int(counts[position])
        if origins_here == 0:
            yield IndicatorResultRow(
                feature_id=cell_id,
                value=None,
                quality_flag="null",
                lineage_json={
                    "reason": (
                        "origin_unconnected"
                        if unconnected[position]
                        else "no_on_network_origins"
                    ),
                    "origin_support": "street_samples",
                },
            )
            continue
        yield IndicatorResultRow(
            feature_id=cell_id,
            value=float(scores[position] / origins_here),
            quality_flag=("low_coverage" if _entry_model_all_fallback(stats) else "ok"),
            lineage_json={
                "destination": dest.key,
                "origin_support": "street_samples",
                "origin_location": "on_network_sample_points",
                "aggregation": "unweighted_mean_over_cell_origins",
                **({"reason": reason} if reason else {}),
                "origins": origins_here,
                **(
                    {"origins_unconnected": int(unconnected[position])}
                    if unconnected[position]
                    else {}
                ),
                "connector": "nearest_routable_edge",
                "max_distance_m": params.accessibility_distance_m,
                **({"unsnapped_destinations": unsnapped} if unsnapped else {}),
                **entry_lineage,
            },
        )


def _distance_kernel(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: GridDistanceParams,
    dest: Destination,
) -> Iterable[IndicatorResultRow]:
    """The walking distance from each cell's representative street point to the
    nearest destination: the distance the grid score cuts, read from the same
    shared search (same network, destinations, horizon and methodology key)."""
    routing = _prepare_grid_routing(ctx, inputs, origin_support="representative")
    if routing is None:
        return
    field = nearest_destination_field(
        network_key=routing.network_key,
        rx_graph=routing.rx_graph,
        edge_index=routing.edge_index,
        network_crs=routing.network_crs,
        destination_rows=destination_rows(inputs, dest),
        destination=dest,
        max_distance_m=params.accessibility_distance_m,
        policy=ctx.methodology,
        shared_artifacts=ctx.shared_artifacts,
    )
    if not field.found:
        for feature_id, _location in routing.origins:
            yield IndicatorResultRow(
                feature_id=feature_id,
                value=None,
                quality_flag="null",
                lineage_json={
                    "reason": "no_destination_in_aoi",
                    "origin": "representative_point",
                },
            )
        return
    yield from _distance_rows(
        routing, field.node_distances(), params, dest, stats=field.stats
    )


def _distance_rows(
    routing: _GridRoutingContext,
    node_distances: Mapping[int, float],
    params: GridDistanceParams,
    dest: Destination,
    stats: Mapping[str, int] | None = None,
) -> Iterable[IndicatorResultRow]:
    """One distance per representative origin — ``_score_rows`` without the score.
    No value where the network search reaches no destination within the horizon, or
    for an origin the network could not accept: never a zero, which would read as a
    destination at the door. A reached value can exceed the horizon by the origin's
    connector and edge leg (the node search is bounded, the leg is added after) and
    is not clipped, so a view at published params reproduces the stored score."""
    quality: QualityFlag = "low_coverage" if _entry_model_all_fallback(stats) else "ok"
    lineage = {
        "destination": dest.key,
        "origin": "representative_point",
        "max_distance_m": params.accessibility_distance_m,
        **_entry_model_lineage(stats),
    }
    for i, (feature_id, location) in enumerate(routing.origins):
        if i % 1024 == 0:
            raise_if_aborted()
        distance = (
            None
            if location.unconnected
            else distance_from_network_location(location, node_distances)
        )
        if distance is None or math.isinf(distance):
            yield IndicatorResultRow(
                feature_id=feature_id,
                value=None,
                quality_flag="null",
                lineage_json={
                    "reason": (
                        "origin_unconnected"
                        if location.unconnected
                        else "beyond_max_distance"
                    ),
                    "origin": "representative_point",
                },
            )
            continue
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=float(distance),
            quality_flag=quality,
            lineage_json={
                **lineage,
                "connector_distance_m": location.connector_distance,
            },
        )


def _destination_inputs(dest: Destination) -> dict[str, Any]:
    """The inputs the grid score and distance of a destination share. Same
    projections as the sample-point distance producer's: the three share one
    nearest-destination search (and one read of the destinations)."""
    return {
        "network": FeatureInput(feature_type_slug="network"),
        "grid_cells": FeatureInput(feature_type_slug="grid_cell", projection="spatial"),
        "regions": FeatureInput(feature_type_slug="region", projection="spatial"),
        "destinations": FeatureInput(
            feature_type_slug=dest.type_slug,
            projection="spatial",
        ),
        **destination_flag_input(dest),
    }


def _build_accessibility(
    dest: Destination,
) -> tuple[dict[str, Any], KernelBody]:
    def body(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> Iterable[IndicatorResultRow]:
        return _accessibility_kernel(ctx, inputs, params, dest)

    return (
        dict(
            slug=grid_access_slug(dest.key),
            name=f"Grid-cell access to {dest.access.phrase}",
            description=(
                "Per-cell access score at one representative street-access "
                "point (point_on_surface of cell ∩ analysis region), routed "
                "over the pedestrian network in one fused pass. Binary "
                "scoring (the published GHSCI method, default): 100 within "
                "500 m, else 0 — NOT a percentage; the population share "
                "lives in the regional pop_pct_* twin. Soft-threshold "
                "scoring (Higgs et al. 2019 sigmoid, scoring="
                "'soft_threshold') is continuous on the same 0–100 scale. "
                "Unreachable and no-destination cells are explicit zeroes. "
                "Under methodology legacy_v4_16 the value is instead legacy "
                "GHSCI's: 100 × the mean of the access scores of the sample "
                "points in the cell, over the cells that hold one; a "
                "category no sample point reaches has no value."
            ),
            category=Topic.ACCESS,
            version="2",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            unit="score_0_100",
            valid_min=0.0,
            valid_max=100.0,
            aggregation_method="weighted_mean",
            metric_family=score_slug(dest.key),
            inputs={
                **_destination_inputs(dest),
                # Optional: the all-origins support (methodology v1) scores
                # every on-network sample point and aggregates to cells. A
                # project without them (grid origin model) keeps the
                # representative-point support, so this must not gate
                # schedulability.
                "sample_points": FeatureInput(
                    feature_type_slug="sample_point",
                    required=False,
                    projection="points",
                    attribute_keys=SAMPLE_POINT_KEYS,
                ),
            },
            parameters=GridAccessibilityParams,
        ),
        body,
    )


def _build_distance(
    dest: Destination,
) -> tuple[dict[str, Any], KernelBody]:
    def body(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> Iterable[IndicatorResultRow]:
        return _distance_kernel(ctx, inputs, params, dest)

    return (
        dict(
            slug=grid_distance_slug(dest.key),
            publication=MetricLabel(
                label=dest.access.label,
                summary=dest.access.summary,
                unit_label="% with access",
                grid_unit_label="metres to the nearest",
            )
            if dest.published
            else None,
            name=f"Walking distance to the nearest {dest.access.phrase}",
            description=(
                "Per-cell walking distance in metres from one representative "
                "street-access point (point_on_surface of cell ∩ analysis region) "
                "to the nearest destination, over the pedestrian network routed by "
                "the project's methodology. The same search the grid access score "
                "cuts at its threshold. Always the representative point, under "
                "every methodology. No value where the network search reaches no "
                "destination within the horizon (accessibility_distance_m), where "
                "no destination exists, or where the origin could not join the "
                "network — never a zero. A reached value can exceed the horizon by "
                "the origin's connector and edge leg."
            ),
            category=Topic.ACCESS,
            version="1",
            computation_kind="direct",
            result_grain="grid_cell",
            value_type="numeric",
            unit="m",
            valid_min=0.0,
            aggregation_method="mean",
            metric_family=score_slug(dest.key),
            inputs=_destination_inputs(dest),
            parameters=GridDistanceParams,
        ),
        body,
    )


_REGISTERED = (
    *register_from_table(ROUTED, _build_accessibility, module=__name__),
    *register_from_table(ROUTED, _build_distance, module=__name__),
)


@indicator(
    slug=grid_access_slug("pt_any"),
    name="Grid-cell access to public transport (any source)",
    description=(
        "Per-cell maximum of the OSM and GTFS public-transport access "
        "scores (same 0–100 score scale as its inputs; see their "
        "descriptions for the binary/soft-threshold semantics). Projects "
        "without GTFS use OSM alone. Where a cell's value is a mean over its "
        "sample points (methodology v1 and legacy_v4_16) it is the mean of "
        "each point's maximum of the two, not the maximum of the two means."
    ),
    category=Topic.ACCESS,
    version="2",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="score_0_100",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="weighted_mean",
    metric_family=score_slug("pt_any"),
    inputs={
        "osm": IndicatorResultInput(
            dependency_indicator_slug=grid_access_slug("pt_osm_any"),
            projection="values",
        ),
        "gtfs": IndicatorResultInput(
            dependency_indicator_slug=grid_access_slug("pt_gtfs_any"),
            projection="values",
            required=False,
        ),
        # A cell's value is the mean of its points' maximum of the two sources
        # (``sp_access_pt_any_score``), which is not the maximum of the two cell
        # means (a cell whose one point reaches only a stop of one source and whose
        # other reaches only the other's is 100, not 50). Read where the cell's value
        # is a mean over its sample points: ``grid_access_from_sample_points`` and the
        # all-origins grid of v1.
        "sp_pt_any": IndicatorResultInput(
            dependency_indicator_slug=score_slug("pt_any"),
            grouped_by="grid_cell",
            aggregation="mean",
            required=False,
        ),
    },
)
def grid_access_pt_any(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    cell_means = inputs.get("sp_pt_any") or {}
    if getattr(ctx.methodology, "grid_access_from_sample_points", False) or (
        # No sample point: the grid fell back to one point per cell (a 0 or 100 each),
        # where the maximum of the two cell values is the point's maximum.
        getattr(ctx.methodology, "all_origin_grid", False) and cell_means
    ):
        return IndicatorResultBatch(
            feature_ids=list(cell_means),
            values=[float(mean) * 100.0 for mean in cell_means.values()],
        )
    present = {
        alias: values
        for alias in ("osm", "gtfs")
        if (values := inputs.get(alias) or {})
    }
    return element_wise_max(present)


@indicator(
    publication=MetricLabel(
        label="Access to any public transport",
        summary="Any public transport stop within a 500 m walk.",
        unit_label="% with access",
        grid_unit_label="metres to the nearest",
    ),
    slug=grid_distance_slug("pt_any"),
    name="Walking distance to the nearest public transport stop (any source)",
    description=(
        "Per-cell minimum of the OSM and GTFS public-transport walking distances "
        "(grid_distance_pt_osm_any_m, grid_distance_pt_gtfs_any_m). A source with "
        "no value counts as unreachable; no value only where neither has one. "
        "Projects without GTFS use OSM alone."
    ),
    category=Topic.ACCESS,
    version="1",
    computation_kind="composite",
    result_grain="grid_cell",
    value_type="numeric",
    unit="m",
    valid_min=0.0,
    aggregation_method="mean",
    metric_family=score_slug("pt_any"),
    inputs={
        "osm": IndicatorResultInput(
            dependency_indicator_slug=grid_distance_slug("pt_osm_any"),
            projection="values_with_nulls",
        ),
        "gtfs": IndicatorResultInput(
            dependency_indicator_slug=grid_distance_slug("pt_gtfs_any"),
            projection="values_with_nulls",
            required=False,
        ),
    },
)
def grid_distance_pt_any(
    _ctx: IndicatorContext,
    inputs: dict[str, Any],
    _params: Any,
) -> IndicatorResultBatch:
    osm: Mapping[Any, float | None] = inputs.get("osm") or {}
    gtfs: Mapping[Any, float | None] = inputs.get("gtfs") or {}
    ids = list({**osm, **gtfs})
    nearest = [
        min((d for d in (osm.get(i), gtfs.get(i)) if d is not None), default=None)
        for i in ids
    ]
    return IndicatorResultBatch(
        feature_ids=ids,
        values=[0.0 if d is None else d for d in nearest],
        nulls=[d is None for d in nearest],
        null_lineage_json={"reason": "no_stop_within_max_distance"},
    )


__all__ = [
    "GridAccessibilityParams",
    "grid_access_pt_any",
    "grid_distance_pt_any",
]
