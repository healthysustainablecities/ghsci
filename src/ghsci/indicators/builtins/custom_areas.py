"""The custom-area grain: the indicators of the user's own polygons (ADR 0020).

An area is not a parent of grid cells. A cell can sit in several areas, each with a
share of its own, and containment is one parent per child, so nothing here declares
``grouped_by``: each kernel reads the areas, the cells or sample points and the upstream
values, and works out which are in which from geometry. That read runs once per phase
(``ctx.shared_artifacts``). A scenario's cells reach it through the same inputs.

    share = area(cell ∩ area) / area(cell)

Three families, each a different formula under its own slug:

- ``area_pop_*``: the region's population-weighted rollups, ``Σ(v·P·share)/Σ(P·share)``
  through ``grouped_population_weighted_mean``, so every rule of ``_weights`` holds. A
  cell's people split across its areas; its value does not.
- ``area_pct_access_500m_*`` and ``area_local_*``: the plain mean of the sample points
  inside the area, legacy's ``point`` source. The access means are percentages.
- ``area_sqkm``, ``area_population``, the counts and two ratios: the area's basics.

Under ``population_border_cells == "share"`` the share is the one the loader stored on
the area (ADR 0021: source-pixel shares, ``cell_people_shares`` / ``cell_area_shares``).
An area with none stored (no population configured), and every area under ``"whole"``,
gets the planar share above, as legacy's ``area_weighted``: legacy apportions an area's
border cells even where it counts the region's whole.

Points (sample points, destinations, intersections) follow the methodology too
(Ruling 16): under the GHSCI method one on an edge shared by areas belongs to the
lowest-id area that covers it, so tiling areas add up; under ``"whole"`` it belongs
to every area it intersects, ADR 0020's rule.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from typing import Any, Literal, NamedTuple, cast

import numpy as np
import shapely
from shapely.strtree import STRtree

from ghsci.indicators._metric_labels import Topic
from ghsci.indicators._weights import effective_population_weight
from ghsci.indicators.builtins._accessibility_config import _CURATED_CRS
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean
from ghsci.indicators.builtins._rollups import ROLLUPS, Rollup
from ghsci.indicators.builtins._spatial_ops import (
    cell_area_km2,
    cell_polygons,
    lattice_cell_bounds,
    methodology_field,
    network_crs,
    point_owners,
    region_area_km2,
    region_polygon,
)
from ghsci.indicators.builtins.accessibility import _intersection_rule
from ghsci.indicators.builtins.city_profile import (
    _DESTINATION_POINTS,
    IntersectionCountParams,
    Ratio,
    _build_ratio,
    _destination_points,
    _network_intersection_points,
)
from ghsci.indicators.builtins.destinations import (
    COUNTED,
    ROUTED,
    Access,
    count_slug,
    grid_access_slug,
    score_slug,
)
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.loaders.builtins._custom_area_shares import (
    CELL_AREA_SHARES_ATTRIBUTE,
    CELL_PEOPLE_SHARES_ATTRIBUTE,
)
from ghsci.spatial.geo import reproject_many

_SHARE = "custom_area_cell_share"
"""What the share is called in a refused weight's message."""

_BOUNDARY_LINEAGE: dict[str, str] = {
    "population_boundary_method": "cell_area_share",
    "boundary_allocation_assumption": (
        "uniform_population_distribution_within_grid_cell"
    ),
}
"""How an area's border cells were apportioned, on every row that weights by them. Not
``population_boundary_lineage``, which claims source-pixel shares."""

_STORED_LINEAGE: dict[str, str] = {
    "weight": "cell_share",
    "assumption": "uniform_population_within_source_pixel",
}
"""Rows weighted by the shares the loader stored on the area (ADR 0021)."""

_STORED_ATTRIBUTE = {
    "people": CELL_PEOPLE_SHARES_ATTRIBUTE,
    "area": CELL_AREA_SHARES_ATTRIBUTE,
}

_AREAS = FeatureInput(feature_type_slug="custom_area", projection="spatial")
_CELLS = FeatureInput(feature_type_slug="grid_cell", projection="spatial")
_POINTS = FeatureInput(feature_type_slug="sample_point", projection="points")
_NETWORK = FeatureInput(feature_type_slug="network", projection="spatial")
_PEOPLE = ObservationInput(
    attribute_key="population_total",
    feature_type_slug="grid_cell",
    projection="values_with_nulls",
)


def area_slug(slug: str) -> str:
    """The custom-area twin of a region or grid slug."""
    return f"area_{slug}"


def _once(ctx: Any, namespace: str, compute: Callable[[], Any]) -> Any:
    """``compute()`` once per phase across this module's slugs. Keyed by the scenario:
    it is what can differ between two reads of one phase's geometry."""
    if ctx is None or ctx.shared_artifacts is None:
        return compute()
    return ctx.shared_artifacts.get_or_compute(namespace, ctx.scenario_id, compute)


def _area_polygons(inputs: dict[str, Any], crs: str) -> Any:
    return reproject_many(
        shapely.from_wkb([area.geometry_wkb_hex for area in inputs["areas"]]),
        src_crs=_CURATED_CRS,
        dst_crs=crs,
    )


def _stored_shares(ctx: Any, area: Any, basis: str) -> dict[str, float] | None:
    """The shares the loader stored on ``area`` for ``basis``, or ``None`` where the
    area has none (no population configured) or the methodology counts border cells
    whole, whose planar region fractions the geodesic stored shares do not tile with."""
    if methodology_field(ctx, "population_border_cells", "share") != "share":
        return None
    stored = (area.attributes_json or {}).get(_STORED_ATTRIBUTE[basis])
    return None if stored is None else cast(dict[str, float], stored)


def _area_lineages(ctx: Any, inputs: dict[str, Any]) -> dict[Any, dict[str, str]]:
    """``{area id: the lineage of a row weighted by its people shares}``, built once
    per call so a kernel looks each area up instead of scanning the list."""
    return {
        area.id: dict(
            _STORED_LINEAGE
            if _stored_shares(ctx, area, "people") is not None
            else _BOUNDARY_LINEAGE
        )
        for area in inputs["areas"]
    }


def _area_point_pairs(ctx: Any, points_xy: Any, polygons: Any, areas: Any) -> Any:
    """``(point index, area index)`` pairs: which areas own which points.

    Under ``population_border_cells == "whole"`` (legacy GHSCI 4.16) every area that
    intersects the point, its edge included, as ADR 0020 had it: a point on an edge
    shared by two areas counts in both, as legacy's ``ST_Intersects``. Otherwise a
    point belongs to every area whose interior holds it and one on boundaries only to
    the lowest-id area that covers it (``point_owners``), so tiling areas add up
    (ADR 0021, Ruling 16): the area grain follows the methodology as the grid does."""
    if methodology_field(ctx, "population_border_cells", "share") == "whole":
        points = np.asarray(shapely.points(np.asarray(points_xy).reshape(-1, 2)))
        if not len(points) or not len(polygons):
            return np.empty((0, 2), dtype=np.intp)
        area_at, point_at = STRtree(points).query(polygons, predicate="intersects")
        pairs = np.column_stack([point_at, area_at]).astype(np.intp)
        return pairs[np.lexsort((pairs[:, 1], pairs[:, 0]))]
    return point_owners(points_xy, polygons, [area.id for area in areas])


def _cell_shares(
    ctx: Any, inputs: dict[str, Any], *, basis: Literal["people", "area"] = "people"
) -> dict[Any, dict[Any, Any]]:
    """``{area id: {cell id: share of the cell inside the area}}``, ``share > 0`` only,
    in id order, so a set of cells gives the same sums however its rows arrived.

    Under ``population_border_cells == "share"`` an area's shares are the ones the
    loader stored on it for ``basis`` (ADR 0021), kept for the cells in ``inputs``.
    An area without them, and every area under ``"whole"``, gets the planar share in
    the network's metric CRS. Capped at 1, as legacy caps it: a cell inside the area
    can come out a rounding error above, and the weight rules refuse that."""

    def planar() -> dict[Any, dict[Any, Any]]:
        crs = network_crs(inputs)
        areas, cells = inputs["areas"], inputs["cells"]
        if crs is None or not areas or not cells:
            return {}
        polygons = _area_polygons(inputs, crs)
        footprints = cell_polygons(
            cells,
            grid_cells_crs=_CURATED_CRS,
            network_crs=crs,
            exact_bounds=lattice_cell_bounds(ctx),
        )
        area_at, cell_at = STRtree(footprints).query(polygons, predicate="intersects")
        touching = footprints[cell_at]
        shares = np.minimum(
            shapely.area(shapely.intersection(polygons[area_at], touching))
            / shapely.area(touching),
            1.0,
        )
        pairs = sorted(
            (str(areas[a].id), str(cells[c].id), int(a), int(c), float(share))
            for a, c, share in zip(area_at, cell_at, shares, strict=True)
            if share > 0
        )
        found: dict[Any, dict[Any, Any]] = {}
        for _, _, a, c, share in pairs:
            found.setdefault(areas[a].id, {})[cells[c].id] = share
        return found

    def compute() -> dict[Any, dict[Any, Any]]:
        areas, cells = inputs["areas"], inputs["cells"]
        stored = {
            area.id: kept
            for area in areas
            if (kept := _stored_shares(ctx, area, basis)) is not None
        }
        found = {} if len(stored) == len(areas) else planar()
        if stored:
            by_text = {str(cell.id): cell.id for cell in cells}
            for area_id, shares in stored.items():
                found[area_id] = {
                    by_text[key]: min(1.0, share)
                    for key, share in sorted(shares.items())
                    if key in by_text and share > 0
                }
        return dict(sorted(found.items(), key=lambda item: str(item[0])))

    rule = methodology_field(ctx, "population_border_cells", "share")
    return cast(
        dict[Any, dict[Any, Any]],
        _once(ctx, f"custom_area_cells:{rule}:{basis}", compute),
    )


def _points_in_areas(ctx: Any, inputs: dict[str, Any]) -> dict[Any, list[Any]]:
    """``{area id: sample-point ids}`` by the methodology's ownership rule
    (:func:`_area_point_pairs`): under the GHSCI method an edge shared by two areas
    counts once, under legacy GHSCI 4.16 in both. Sample points are stored in the
    network's CRS, so the areas move."""

    def compute() -> dict[Any, list[Any]]:
        crs = network_crs(inputs)
        points = inputs["points"]
        if crs is None or not inputs["areas"] or not len(points):
            return {}
        areas = inputs["areas"]
        pairs = _area_point_pairs(
            ctx,
            np.column_stack([points.x, points.y]),
            _area_polygons(inputs, crs),
            areas,
        )
        found: dict[Any, list[Any]] = {}
        for p, a in pairs.tolist():
            found.setdefault(areas[a].id, []).append(points.ids[p])
        return found

    rule = methodology_field(ctx, "population_border_cells", "share")
    return cast(dict[Any, list[Any]], _once(ctx, f"custom_area_points:{rule}", compute))


class _Row(NamedTuple):
    """What ``grouped_population_weighted_mean`` reads of a value or weight row."""

    feature_id: Any
    value_numeric: float | None


def _weighted_mean(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    """One group per call, because a cell's share differs between its areas and the
    shared kernel takes one multiplier per child."""
    values, people = inputs["value"], inputs["people"]
    keep_null_weights = (
        methodology_field(ctx, "regional_mean_missing_cells", "leave_out")
        == "count_weight"
    )
    lineages = _area_lineages(ctx, inputs)
    for area_id, shares in _cell_shares(ctx, inputs, basis="people").items():
        cells = [cell for cell in shares if cell in values]
        for row in grouped_population_weighted_mean(
            {area_id: [_Row(cell, values[cell]) for cell in cells]},
            {area_id: [_Row(cell, people.get(cell)) for cell in cells]},
            shares,
            multiplier_attribute_key=_SHARE,
            keep_null_weights=keep_null_weights,
        ):
            yield IndicatorResultRow(
                feature_id=row.feature_id,
                value=row.value,
                lineage_json=dict(lineages[row.feature_id]),
            )


#: The region's population-weighted rollups. The unweighted ``mean_*`` have no twin:
#: legacy's source is one per aggregation, and the means of the sample points cover
#: the plain reading.
_WEIGHTED: tuple[Rollup, ...] = tuple(
    rollup
    for rollup in ROLLUPS
    if rollup.to_grain == "region" and rollup.weighting == "population"
)


def _build_weighted(rollup: Rollup) -> tuple[dict[str, Any], KernelBody]:
    return dict(
        slug=area_slug(rollup.slug),
        name=f"{rollup.name}, per custom area",
        description=(
            f"Per-area population-weighted mean of upstream {rollup.base_slug!r}: each "
            "grid cell weighs its 'population_total' times the share of its people "
            "inside the custom area (under the GHSCI method the share its source "
            "pixels place there, under legacy GHSCI 4.16 the planar share of the "
            "cell's area), so a cell straddling two areas gives each its share of "
            f"the people. The custom-area twin of {rollup.slug!r}."
        ),
        category=rollup.category,
        output_of=rollup.slug,
        version="1",
        computation_kind="composite",
        result_grain="custom_area",
        value_type="numeric",
        unit=rollup.unit,
        valid_min=rollup.valid_min,
        valid_max=rollup.valid_max,
        aggregation_method="weighted_mean",
        inputs={
            "value": IndicatorResultInput(
                dependency_indicator_slug=rollup.base_slug,
                projection="values_with_nulls",
            ),
            "people": _PEOPLE,
            "areas": _AREAS,
            "cells": _CELLS,
            "network": _NETWORK,
        },
    ), _weighted_mean


# The walkability z-scores per area (ADR 0021, decision 5): the population-weighted
# mean of the cell z-scores, the same arithmetic as ``_WEIGHTED``. They are declared
# here and not as ``Rollup`` rows, which would also generate region ``pop_z_*``
# indicators: new region outputs the legacy city table never had. So these three have
# no region twin, and stay out of ``AREA_TWINS``.
_Z_BASES: tuple[str, ...] = (
    "z_local_nh_population_density",
    "z_local_nh_intersection_density",
    "z_local_daily_living",
)


def _build_z_weighted(base_slug: str) -> tuple[dict[str, Any], KernelBody]:
    spec, kernel = _build_weighted(
        Rollup(
            base_slug=base_slug,
            to_grain="region",
            slug=f"pop_{base_slug}",
            name=f"Population-weighted {base_slug}",
            unit="z_score",
            category=Topic.WALKABILITY,
            valid_min=None,
        )
    )
    spec["output_of"] = base_slug
    spec["description"] = (
        f"Per-area population-weighted mean of the cell z-score {base_slug!r} "
        "(relative to 25 cities): each grid cell weighs its 'population_total' times "
        "the share of its people inside the custom area (under the GHSCI method the "
        "share its source pixels place there, under legacy GHSCI 4.16 the planar "
        "share of the cell's area). No region twin."
    )
    return spec, kernel


class _PointMean(NamedTuple):
    """One sample-point base averaged over the points inside each area."""

    base_slug: str
    slug: str
    name: str
    category: Topic
    unit: str | None
    valid_min: float | None
    valid_max: float | None
    scale: float


def _point_mean_kernel(scale: float) -> KernelBody:
    def kernel(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> Iterable[IndicatorResultRow]:
        values = inputs["value"]
        for area_id, points in _points_in_areas(ctx, inputs).items():
            valued = [
                value
                for point in points
                if (value := values.get(point)) is not None and math.isfinite(value)
            ]
            if valued:
                yield IndicatorResultRow(
                    feature_id=area_id,
                    value=scale * math.fsum(valued) / len(valued),
                )

    return kernel


def _build_point_mean(row: _PointMean) -> tuple[dict[str, Any], KernelBody]:
    return dict(
        slug=row.slug,
        name=row.name,
        description=(
            f"Plain mean of upstream {row.base_slug!r} over the sample points inside "
            "each custom area, every point counted once (legacy "
            "``aggregation_source: point``). Unlike the population-weighted figure, an "
            "area where nobody lives has one."
        ),
        category=row.category,
        output_of=row.base_slug,
        version="1",
        computation_kind="composite",
        result_grain="custom_area",
        value_type="numeric",
        unit=row.unit,
        valid_min=row.valid_min,
        valid_max=row.valid_max,
        aggregation_method="mean",
        inputs={
            "value": IndicatorResultInput(
                dependency_indicator_slug=row.base_slug, projection="values"
            ),
            "areas": _AREAS,
            "points": _POINTS,
            "network": _NETWORK,
        },
    ), _point_mean_kernel(row.scale)


_ACCESS_PHRASES = [
    *((dest.key, cast(Access, dest.access).phrase) for dest in ROUTED),
    ("pt_any", "public transport (any source)"),
]

_POINT_MEANS: tuple[_PointMean, ...] = (
    *(
        _PointMean(
            base_slug=score_slug(key),
            slug=area_slug(grid_access_slug(key)),
            name=f"Sample points with access to {phrase}, per custom area",
            category=Topic.ACCESS,
            unit="percent_0_100",
            valid_min=0.0,
            valid_max=100.0,
            scale=100.0,
        )
        for key, phrase in _ACCESS_PHRASES
    ),
    *(
        _PointMean(
            base_slug=rollup.base_slug,
            slug=area_slug(rollup.slug),
            name=f"{rollup.name.replace('Grid-cell', 'Sample-point')}, per custom area",
            category=rollup.category,
            unit=rollup.unit,
            valid_min=rollup.valid_min,
            valid_max=rollup.valid_max,
            scale=1.0,
        )
        for rollup in ROLLUPS
        if rollup.to_grain == "grid_cell"
    ),
)


class _DestCount(NamedTuple):
    slug: str
    name: str
    noun: str
    criterion: str


_DEST_COUNTS: tuple[_DestCount, ...] = tuple(
    _DestCount(
        slug=area_slug(count_slug(dest.key)),
        name=f"Destination count per custom area: {str(dest.count_noun).lower()}",
        noun=str(dest.count_noun).lower(),
        criterion=dest.criterion,
    )
    for dest in COUNTED
)
"""One row per counted destination, over the list the grid and region counts use."""


def _dest_count_kernel(criterion: str) -> KernelBody:
    def kernel(
        ctx: IndicatorContext, inputs: dict[str, Any], params: Any
    ) -> Iterable[IndicatorResultRow]:
        crs = network_crs(inputs)
        areas = inputs["areas"]
        if crs is None or not areas:
            return
        points = _destination_points(inputs["destinations"], criterion, crs)
        counts = np.zeros(len(areas), dtype=int)
        pairs = _area_point_pairs(ctx, points, _area_polygons(inputs, crs), areas)
        np.add.at(counts, pairs[:, 1], 1)
        for area, count in zip(areas, counts.tolist(), strict=True):
            yield IndicatorResultRow(feature_id=area.id, value=count)

    return kernel


def _build_dest_count(row: _DestCount) -> tuple[dict[str, Any], KernelBody]:
    return dict(
        slug=row.slug,
        name=row.name,
        description=(
            f"Number of {row.criterion!r} destinations in each custom area: a point "
            "inside one area counts there. Under the GHSCI method a point on an edge "
            "shared by areas counts in the lowest-id one, so tiling areas add up to "
            "the region's count; under legacy GHSCI 4.16 it counts in each."
        ),
        category=Topic.DESTINATIONS,
        output_of=count_slug(row.slug.removeprefix("area_dest_count_")),
        version="1",
        computation_kind="direct",
        result_grain="custom_area",
        value_type="numeric",
        unit="count",
        valid_min=0.0,
        aggregation_method="sum",
        inputs={
            "areas": _AREAS,
            "network": _NETWORK,
            "destinations": _DESTINATION_POINTS,
        },
    ), _dest_count_kernel(row.criterion)


_AREA_RATIOS: tuple[Ratio, ...] = (
    Ratio(
        slug="area_pop_per_sqkm",
        name="Population density per custom area",
        description=(
            "'area_population' over 'area_sqkm': people per km² of the part of each "
            "custom area inside the analysis region."
        ),
        grain="custom_area",
        unit="people_per_km2",
        numerator=("population", "area_population"),
        denominator=("area", "area_sqkm"),
        category=Topic.DENSITY,
        aggregation_method="weighted_mean",
        output_of="pop_per_sqkm",
    ),
    Ratio(
        slug="area_intersections_per_sqkm",
        name="Intersection density per custom area",
        description=(
            "'area_intersection_count' over 'area_sqkm': street intersections per km² "
            "of the part of each custom area inside the analysis region."
        ),
        grain="custom_area",
        unit="intersections_per_km2",
        numerator=("count", "area_intersection_count"),
        denominator=("area", "area_sqkm"),
        category=Topic.CITY_PROFILE,
        aggregation_method="weighted_mean",
        output_of="intersections_per_sqkm",
    ),
)

AREA_TWINS: dict[str, str] = {
    "area_green_cover_pct": "green_cover_pct",
    **{area_slug(rollup.slug): rollup.slug for rollup in _WEIGHTED},
    "area_pop_per_sqkm": "pop_per_sqkm",
    "area_intersections_per_sqkm": "intersections_per_sqkm",
}
"""Custom-area slug → the region slug it is the twin of: the per-person and per-km²
figures, which mean the same thing on polygons of any size and read against the city's
own. The only ones a map may colour by: a count would paint polygon size."""


@indicator(
    slug="area_sqkm",
    name="Area of each custom area",
    description=(
        "Area in km² of the part of each custom area inside the analysis region, "
        "measured as the region is: geodesic, or planar in the project's metric CRS "
        "under a methodology that asks."
    ),
    category=Topic.CITY_PROFILE,
    output_of="region_area_sqkm",
    version="1",
    computation_kind="direct",
    result_grain="custom_area",
    value_type="numeric",
    unit="km2",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={"areas": _AREAS},
)
def compute_area_sqkm(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    method = methodology_field(ctx, "region_area", "geodesic")
    for area in inputs["areas"]:
        km2, lineage = region_area_km2(area, region_polygon(area), method)
        yield IndicatorResultRow(feature_id=area.id, value=km2, lineage_json=lineage)


@indicator(
    slug="area_population",
    name="Population of each custom area",
    description=(
        "People in each custom area: every overlapping grid cell's "
        "'population_total' times the share of its people inside the custom area. "
        "Under the GHSCI method that share comes from the source pixels, people "
        "assumed spread evenly within a pixel; under legacy GHSCI 4.16 it is the "
        "planar share of the cell's area, people spread evenly within a cell. "
        "Counts every cell, under "
        "every methodology; legacy's ``pop_est`` stops at the cells of its grid table."
    ),
    category=Topic.CITY_PROFILE,
    output_of="region_population",
    version="1",
    computation_kind="direct",
    result_grain="custom_area",
    value_type="numeric",
    unit="people",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "people": _PEOPLE,
        "areas": _AREAS,
        "cells": _CELLS,
        "network": _NETWORK,
    },
)
def compute_area_population(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    people = inputs["people"]
    lineages = _area_lineages(ctx, inputs)
    for area_id, shares in _cell_shares(ctx, inputs, basis="people").items():
        context = f"custom area population, area_id={area_id!r}"
        yield IndicatorResultRow(
            feature_id=area_id,
            value=math.fsum(
                effective_population_weight(
                    people.get(cell),
                    share,
                    feature_id=cell,
                    attribute_key=_SHARE,
                    context=context,
                )
                for cell, share in shares.items()
            ),
            lineage_json=dict(lineages[area_id]),
        )


@indicator(
    slug="area_grid_cell_count",
    name="Grid cells in each custom area",
    description="Number of grid cells with any of their area inside the custom area.",
    category=Topic.CITY_PROFILE,
    version="1",
    computation_kind="direct",
    result_grain="custom_area",
    value_type="numeric",
    unit="count",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={"areas": _AREAS, "cells": _CELLS, "network": _NETWORK},
)
def compute_area_grid_cell_count(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    for area_id, shares in _cell_shares(ctx, inputs, basis="area").items():
        yield IndicatorResultRow(feature_id=area_id, value=len(shares))


@indicator(
    slug="area_sample_point_count",
    name="Sample points in each custom area",
    description=(
        "Number of sample points inside the custom area. A point on an edge shared "
        "by areas counts in the lowest-id one under the GHSCI method, in each under "
        "legacy GHSCI 4.16."
    ),
    category=Topic.CITY_PROFILE,
    output_of="urban_sample_point_count",
    version="1",
    computation_kind="direct",
    result_grain="custom_area",
    value_type="numeric",
    unit="count",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={"areas": _AREAS, "points": _POINTS, "network": _NETWORK},
)
def compute_area_sample_point_count(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    points = _points_in_areas(ctx, inputs)
    for area in inputs["areas"]:
        yield IndicatorResultRow(feature_id=area.id, value=len(points.get(area.id, ())))


@indicator(
    slug="area_intersection_count",
    name="Street intersections in each custom area",
    description=(
        "Consolidated street intersections inside the custom area. One on an edge "
        "shared by areas counts in the lowest-id one under the GHSCI method "
        "(ADR 0021), in each under legacy GHSCI 4.16."
    ),
    category=Topic.CITY_PROFILE,
    output_of="intersection_count",
    version="1",
    computation_kind="direct",
    result_grain="custom_area",
    value_type="numeric",
    unit="count",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={"areas": _AREAS, "network": _NETWORK},
    parameters=IntersectionCountParams,
)
def compute_area_intersection_count(
    ctx: IndicatorContext, inputs: dict[str, Any], params: IntersectionCountParams
) -> Iterable[IndicatorResultRow]:
    found = _network_intersection_points(
        inputs,
        params.intersection_count_tolerance_m,
        None if ctx is None else ctx.shared_artifacts,
        _intersection_rule(ctx),
    )
    if found is None or not inputs["areas"]:
        return
    points, crs = found
    areas = inputs["areas"]
    pairs = _area_point_pairs(ctx, points, _area_polygons(inputs, crs), areas)
    counts = np.bincount(pairs[:, 1], minlength=len(areas))
    for area, count in zip(areas, counts.tolist(), strict=True):
        yield IndicatorResultRow(feature_id=area.id, value=count)


@indicator(
    slug="area_green_cover_pct",
    name="Green cover per custom area",
    description=(
        "Percentage of the custom area's valid Sentinel-2 land that is green: "
        "100 × Σ s·A·valid·green / Σ s·A·valid over the grid cells it overlaps, "
        "where s is the share of the cell inside the area, A the cell's area, "
        "valid its 'ndvi_valid_share' and green its 'green_share'. A rate over land, "
        "so a cell the imagery saw little of counts for little; a cell with no clear "
        "pixel counts for nothing, and an area with none has no value. It is "
        "cell-based (Σ s·A·valid·green), so it comes close to the region's "
        "pixel-exact 'green_cover_pct' but does not equal it. Only in a project with green "
        "space enabled."
    ),
    category=Topic.CITY_PROFILE,
    output_of="green_cover_pct",
    version="1",
    computation_kind="direct",
    result_grain="custom_area",
    value_type="numeric",
    unit="percent",
    valid_min=0.0,
    valid_max=100.0,
    aggregation_method="weighted_mean",
    inputs={
        "green": ObservationInput(
            attribute_key="green_share",
            feature_type_slug="grid_cell",
            projection="values",
        ),
        "valid": ObservationInput(
            attribute_key="ndvi_valid_share",
            feature_type_slug="grid_cell",
            projection="values",
        ),
        "areas": _AREAS,
        "cells": _CELLS,
        "network": _NETWORK,
    },
)
def compute_area_green_cover(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    green, valid = inputs["green"], inputs["valid"]
    land = {
        cell.id: cell_area_km2(cell) * valid[cell.id]
        for cell in inputs["cells"]
        if green.get(cell.id) is not None and (valid.get(cell.id) or 0) > 0
    }
    lineages = _area_lineages(ctx, inputs)
    for area_id, shares in _cell_shares(ctx, inputs, basis="area").items():
        seen = [
            (share * land[cell], cell) for cell, share in shares.items() if cell in land
        ]
        total = math.fsum(weight for weight, _ in seen)
        if total <= 0:
            continue
        yield IndicatorResultRow(
            feature_id=area_id,
            value=100.0 * math.fsum(w * green[cell] for w, cell in seen) / total,
            lineage_json=dict(lineages[area_id]),
        )


_REGISTERED = (
    *register_from_table(_WEIGHTED, _build_weighted, module=__name__),
    *register_from_table(_Z_BASES, _build_z_weighted, module=__name__),
    *register_from_table(_POINT_MEANS, _build_point_mean, module=__name__),
    *register_from_table(_AREA_RATIOS, _build_ratio, module=__name__),
    *register_from_table(_DEST_COUNTS, _build_dest_count, module=__name__),
)


__all__ = [
    "AREA_TWINS",
    "area_slug",
    "compute_area_grid_cell_count",
    "compute_area_intersection_count",
    "compute_area_population",
    "compute_area_sample_point_count",
    "compute_area_sqkm",
]
