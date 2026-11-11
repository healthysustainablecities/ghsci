"""The custom-area grain: the indicators of the user's own polygons (ADR 0020).

An area is not a parent of grid cells. A cell can sit in several areas, each with a
share of its own, and containment is one parent per child, so nothing here declares
``grouped_by``: each kernel reads the areas, the cells or sample points and the upstream
values, and works out which are in which from geometry. That read runs once per phase
(``ctx.shared_artifacts``). A scenario's cells reach it through the same inputs, but
under "share" a cell a scenario adds has no stored share and is not counted: compute
its share when scenarios open (scenario runs are refused today).

    share = area(cell ∩ area) / area(cell)

Four families, each a different formula under its own slug (all registered here):

- ``area_pop_*``: the region's population-weighted rollups, ``Σ(v·P·share)/Σ(P·share)``
  through ``grouped_population_weighted_mean``, so every rule of ``_weights`` holds. A
  cell's people split across its areas; its value does not.
- ``area_pct_access_500m_*`` and ``area_local_*``: the plain mean of the sample points
  inside the area, legacy's ``point`` source. The access means are percentages.
- ``z_*``: the three walkability z-scores, the same weighted mean (``_Z_COMPONENTS``).
- ``area_sqkm``, ``area_population``, ``area_grid_cell_count``,
  ``area_sample_point_count``, ``area_intersection_count``, ``area_green_cover_pct``,
  the nine destination counts (``_DEST_COUNTS``) and two ratios
  (``area_pop_per_sqkm``, ``area_intersections_per_sqkm``): the area's basics.

Under ``population_border_cells == "share"`` the people share is the one the loader
stored on the area (ADR 0021: source-pixel shares, ``cell_people_shares``; land
quantities read ``cell_area_shares``). An area with none stored is an error. Under
``"whole"`` the loader stores none and every area gets the planar share above, as
legacy's ``area_weighted``: legacy apportions an area's border cells even where it
counts the region's whole.

Destinations and intersections are counted by the file, under every methodology (ADR
0021, ``_area_point_counts``). In a file whose areas do not overlap each point counts
once, a point on an edge two areas share in one of them, drawn by a fixed-seed hash of
its coordinates (``owned_counts``), so tiling areas add up to the region. In a file
whose areas overlap (the loader's ``file_overlaps``) a point counts in every area that
``covers`` it, so a district and each of its barrios count the points on their edges. A
sample point is in every area that ``covers`` it: its means keep a point on a shared
edge in both areas.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Literal, NamedTuple, cast

import numpy as np
import shapely
from shapely.strtree import STRtree

from ghsci.indicators._metric_labels import Topic
from ghsci.indicators._weights import (
    effective_population_weight,
    population_boundary_lineage,
)
from ghsci.indicators.builtins._accessibility_config import _CURATED_CRS
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean
from ghsci.indicators.builtins._rollups import ROLLUPS, Rollup
from ghsci.indicators.builtins._spatial_ops import (
    cell_polygons,
    lattice_cell_bounds,
    methodology_field,
    network_crs,
    owned_counts,
    points_per_polygon,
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
from ghsci.indicators.builtins.composites import _Z_COMPONENTS, _ZComponent
from ghsci.indicators.builtins.destinations import (
    COUNTED,
    ROUTED,
    Access,
    count_slug,
    grid_access_slug,
    score_slug,
)
from ghsci.indicators.builtins.green_space import _percent
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins._custom_area_file import FILE_OVERLAPS_ATTRIBUTE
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
"""How an area's border cells were apportioned under ``"whole"``, on every row that
weights by them. Not ``population_boundary_lineage``, which claims source-pixel
shares; under ``"share"`` the rows use that schema."""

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


def _area_point_counts(inputs: dict[str, Any], points_xy: Any, crs: str) -> Any:
    """How many of ``points_xy`` (destinations or intersections, in ``crs``) each area
    counts, as an int64 array in area order: in every area that covers a point when
    the areas' file overlaps (``FILE_OVERLAPS_ATTRIBUTE``), else each point once."""
    polygons = _area_polygons(inputs, crs)
    if any(
        (area.attributes_json or {}).get(FILE_OVERLAPS_ATTRIBUTE, False)
        for area in inputs["areas"]
    ):
        return points_per_polygon(points_xy, polygons, predicate="covers").astype(
            np.int64
        )
    return owned_counts(points_xy, polygons)


def _stored_shares(area: Any, basis: str) -> dict[str, float]:
    """The shares the loader stored on ``area`` for ``basis``; the area is refused
    without them (the loader writes them under the GHSCI method)."""
    stored = (area.attributes_json or {}).get(_STORED_ATTRIBUTE[basis])
    if stored is None:
        raise ValueError(
            f"custom area {area.id} has no stored cell shares; "
            "re-run the custom areas loader"
        )
    return cast(dict[str, float], stored)


def _lineage(ctx: Any, *, kept_null_weights: bool) -> dict[str, Any]:
    """The lineage of a row weighted by its areas' people shares: the same for every
    area under a method. Under ``"share"`` the region's schema; it says the cells
    without a value stayed in the denominator exactly when the kernel kept them
    (``keep_null_weights=True``). Copy it into each row."""
    if methodology_field(ctx, "population_border_cells", "share") == "share":
        return dict(
            population_boundary_lineage(
                "share",
                missing_cells="count_weight" if kept_null_weights else "leave_out",
            )
        )
    lineage: dict[str, Any] = dict(_BOUNDARY_LINEAGE)
    if kept_null_weights:
        lineage["cells_without_a_value"] = "people_kept_in_the_denominator"
    return lineage


def _read_cell_shares(
    ctx: Any, inputs: dict[str, Any], *, basis: Literal["people", "area"] = "people"
) -> dict[Any, dict[Any, Any]]:
    """``{area id: {cell id: share of the cell inside the area}}``, ``share > 0`` only,
    in id order, so a set of cells gives the same sums however its rows arrived.

    Under ``population_border_cells == "share"`` an area's shares are the ones the
    loader stored on it for ``basis`` (ADR 0021), kept for the cells in ``inputs``.
    An area without them is refused. Every area under ``"whole"`` gets the planar share
    in the network's metric CRS. Capped at 1, as legacy caps it: a cell inside the area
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
        if rule == "whole":
            found = planar()
        else:
            by_text = {str(cell.id): cell.id for cell in inputs["cells"]}
            found = {
                area.id: {
                    by_text[key]: min(1.0, share)
                    for key, share in sorted(_stored_shares(area, basis).items())
                    if key in by_text and share > 0
                }
                for area in inputs["areas"]
            }
        return dict(sorted(found.items(), key=lambda item: str(item[0])))

    rule = methodology_field(ctx, "population_border_cells", "share")
    return cast(
        dict[Any, dict[Any, Any]],
        _once(
            ctx,
            f"custom_area_cells:{rule}" + ("" if rule == "whole" else f":{basis}"),
            compute,
        ),
    )


def _points_in_areas(ctx: Any, inputs: dict[str, Any]) -> dict[Any, list[Any]]:
    """``{area id: sample-point ids}``: every area that ``covers`` the point, its edge
    included, under every methodology, so a point on an edge two areas share is in
    both (ADR 0021). Sample points are stored in the network's CRS, so the areas
    move."""

    def compute() -> dict[Any, list[Any]]:
        crs = network_crs(inputs)
        points = inputs["points"]
        if crs is None or not inputs["areas"] or not len(points):
            return {}
        areas = inputs["areas"]
        area_at, point_at = STRtree(
            np.asarray(shapely.points(points.x, points.y))
        ).query(_area_polygons(inputs, crs), predicate="covers")
        found: dict[Any, list[Any]] = {}
        for p, a in sorted(zip(point_at.tolist(), area_at.tolist(), strict=True)):
            found.setdefault(areas[a].id, []).append(points.ids[p])
        return found

    return cast(dict[Any, list[Any]], _once(ctx, "custom_area_points", compute))


class _Row(NamedTuple):
    """What ``grouped_population_weighted_mean`` reads of a value or weight row."""

    feature_id: Any
    value_numeric: float | None


def _weighted_mean(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    """The region's rule for cells without a value (``regional_mean_missing_cells``)."""
    return _weighted(
        ctx,
        inputs,
        keep_null_weights=(
            methodology_field(ctx, "regional_mean_missing_cells", "leave_out")
            == "count_weight"
        ),
    )


def _weighted(
    ctx: IndicatorContext, inputs: dict[str, Any], *, keep_null_weights: bool
) -> Iterable[IndicatorResultRow]:
    """One group per call, because a cell's share differs between its areas and the
    shared kernel takes one multiplier per child."""
    values, people = inputs["value"], inputs["people"]
    lineage = _lineage(ctx, kept_null_weights=keep_null_weights)
    for area_id, shares in _read_cell_shares(ctx, inputs, basis="people").items():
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
                lineage_json=dict(lineage),
            )


#: The region's population-weighted rollups. The unweighted ``mean_*`` have no twin:
#: legacy's source is one per aggregation, and the means of the sample points cover
#: the plain reading.
_WEIGHTED: tuple[Rollup, ...] = tuple(
    rollup
    for rollup in ROLLUPS
    if rollup.to_grain == "region" and rollup.weighting == "population"
)


def _weighted_spec(
    *,
    slug: str,
    base_slug: str,
    output_of: str,
    name: str,
    description: str,
    unit: str,
    category: Topic,
    valid_min: float | None,
    valid_max: float | None,
) -> dict[str, Any]:
    """The spec of one population-weighted per-area mean of ``base_slug``. ``slug`` is
    the final area slug: the caller applies ``area_slug``."""
    return dict(
        slug=slug,
        name=name,
        description=description,
        category=category,
        output_of=output_of,
        version="1",
        computation_kind="composite",
        result_grain="custom_area",
        value_type="numeric",
        unit=unit,
        valid_min=valid_min,
        valid_max=valid_max,
        aggregation_method="weighted_mean",
        inputs={
            "value": IndicatorResultInput(
                dependency_indicator_slug=base_slug,
                projection="values_with_nulls",
            ),
            "people": _PEOPLE,
            "areas": _AREAS,
            "cells": _CELLS,
            "network": _NETWORK,
        },
    )


def _build_weighted(rollup: Rollup) -> tuple[dict[str, Any], KernelBody]:
    return _weighted_spec(
        slug=area_slug(rollup.slug),
        base_slug=rollup.base_slug,
        output_of=rollup.slug,
        name=f"{rollup.name}, per custom area",
        description=(
            f"Per-area population-weighted mean of upstream {rollup.base_slug!r}: each "
            "grid cell weighs its 'population_total' times the share of its people "
            "inside the custom area (under the GHSCI method the share its source "
            "pixels place there, under legacy GHSCI 4.16 the planar share of the "
            "cell's area), so a cell straddling two areas gives each its share of "
            f"the people. The custom-area twin of {rollup.slug!r}."
        ),
        unit=rollup.unit,
        category=rollup.category,
        valid_min=rollup.valid_min,
        valid_max=rollup.valid_max,
    ), _weighted_mean


ADDS_UP_RELATIVE_TOLERANCE = 1e-6
"""The areas' people sum to the region's within this share of the region's (ADR 0021)."""


def areas_add_up(
    area_people: Sequence[float | None], region_population: float | None
) -> bool:
    """Whether the areas' people sum to the region's population within a relative
    ``ADDS_UP_RELATIVE_TOLERANCE``. No areas, no usable region population, or an
    area without people claims nothing."""
    if not area_people or region_population is None:
        return False
    if not (math.isfinite(region_population) and region_population > 0):
        return False
    if any(p is None or not math.isfinite(p) for p in area_people):
        return False
    total = math.fsum(cast(Sequence[float], area_people))
    return (
        abs(total - region_population) <= ADDS_UP_RELATIVE_TOLERANCE * region_population
    )


def areas_population(area_people: Sequence[float | None]) -> float | None:
    """The areas' people summed; None without areas, or when an area has no finite
    count."""
    if not area_people or any(p is None or not math.isfinite(p) for p in area_people):
        return None
    return math.fsum(cast(Sequence[float], area_people))


AreasShortfall = Literal["overlap", "border_cells_whole", "partial"]
"""Why the areas' people do not add up to the region's. Above the region's: the file's
areas overlap, so people in shared parts count in each. Below it: the region counts
every grid cell touching it whole (legacy GHSCI 4.16's ``population_border_cells ==
"whole"``), so it holds people no area does; or the areas leave part of the region
out."""


def areas_shortfall(
    *,
    area_people: Sequence[float | None],
    region_population: float | None,
    methodology: str | None,
) -> AreasShortfall | None:
    """Why the areas do not add up (``areas_add_up``), read from the sign of the gap:
    only overlap puts more people in the areas than in the region, and only whole
    border cells or a partial cover put fewer. None when they add up.

    None too, with no reason and so no note, unless both totals are known: the areas'
    (``areas_population``) and the region's, finite and above zero. A total not yet
    computed is not a shortfall.

    ``methodology`` is the one the results were computed with (None: no run yet, so
    no claim that the region counts its border cells whole)."""
    total = areas_population(area_people)
    if total is None or region_population is None:
        return None
    if not (math.isfinite(region_population) and region_population > 0):
        return None
    if areas_add_up(area_people, region_population):
        return None
    if total > region_population:
        return "overlap"
    border_cells_whole = (
        methodology is not None
        and resolve_methodology(methodology).population_border_cells == "whole"
    )
    return "border_cells_whole" if border_cells_whole else "partial"


# The walkability z-scores per area (ADR 0021, decision 5): the population-weighted
# mean of the cell z-scores, the same arithmetic as ``_WEIGHTED``. They are declared
# here and not as ``Rollup`` rows, which would also generate region ``pop_z_*``
# indicators: new region outputs the legacy city table never had. So these three have
# no region twin, and stay out of ``AREA_TWINS``.
def _z_weighted_mean(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    """A cell without a z-score is no cell: a null z is not a zero z, whatever the
    methodology says of cells without a value."""
    return _weighted(ctx, inputs, keep_null_weights=False)


def _build_z_weighted(z: _ZComponent) -> tuple[dict[str, Any], KernelBody]:
    base_slug = f"z_{z.base_slug}"
    label = z.publication.label
    return _weighted_spec(
        slug=area_slug(f"pop_{base_slug}"),
        base_slug=base_slug,
        output_of=base_slug,
        name=f"Population-weighted {label[0].lower()}{label[1:]}, per custom area",
        description=(
            f"Per-area population-weighted mean of the cell z-score {base_slug!r} "
            "(relative to 25 cities): each grid cell weighs its 'population_total' "
            "times the share of its people inside the custom area (under the GHSCI "
            "method the share its source pixels place there, under legacy GHSCI 4.16 "
            "the planar share of the cell's area). No region twin."
        ),
        unit="z_score",
        category=Topic.WALKABILITY,
        valid_min=None,
        valid_max=None,
    ), _z_weighted_mean


_WALKABILITY = "all_cities_walkability"
"""The cell walkability index the report's walkability map colours by."""


@indicator(
    **_weighted_spec(
        slug=area_slug(f"pop_{_WALKABILITY}"),
        base_slug=_WALKABILITY,
        output_of=_WALKABILITY,
        name="Population-weighted walkability relative to 25 cities, per custom area",
        description=(
            "Per-area population-weighted mean of the cell walkability score "
            "'all_cities_walkability' (the sum of three z-scores relative to 25 "
            "cities): each grid cell weighs its 'population_total' times the share "
            "of its people inside the custom area (under the GHSCI method the share "
            "its source pixels place there, under legacy GHSCI 4.16 the planar share "
            "of the cell's area). No region twin."
        ),
        unit="z_score",
        category=Topic.WALKABILITY,
        valid_min=None,
        valid_max=None,
    )
)
def area_pop_all_cities_walkability(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    """The walkability index per area: the population-weighted mean of the cell
    ``all_cities_walkability``, which the report colours its map by. Like the z-score
    terms it has no region twin and stays out of ``AREA_TWINS``."""
    return _z_weighted_mean(ctx, inputs, params)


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
    region_slug: str
    criterion: str


_DEST_COUNTS: tuple[_DestCount, ...] = tuple(
    _DestCount(
        slug=area_slug(count_slug(dest.key)),
        name=f"Destination count per custom area: {str(dest.count_noun).lower()}",
        region_slug=count_slug(dest.key),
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
        counts = _area_point_counts(inputs, points, crs)
        for area, count in zip(areas, counts.tolist(), strict=True):
            yield IndicatorResultRow(feature_id=area.id, value=count)

    return kernel


def _build_dest_count(row: _DestCount) -> tuple[dict[str, Any], KernelBody]:
    return dict(
        slug=row.slug,
        name=row.name,
        description=(
            f"Number of {row.criterion!r} destinations in each custom area: each "
            "point once; a point on an edge two areas share in one of them, by a "
            "seeded draw — in a file whose areas overlap, in every area that touches "
            "it."
        ),
        category=Topic.DESTINATIONS,
        output_of=row.region_slug,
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
own. A map may colour by these, and by the twin-less figures the report maps; never by a
count, which would paint polygon size."""

AREA_MAPS: dict[str, str] = {
    "walkability": area_slug(f"pop_{_WALKABILITY}"),
    "population_density": "area_pop_per_sqkm",
    "intersection_density": "area_intersections_per_sqkm",
    "public_transport": "area_pop_pct_access_500m_pt_gtfs_freq_20_score",
    "public_open_space": "area_pop_pct_access_500m_public_open_space_large_score",
    "green_cover": "area_green_cover_pct",
    "green_space_access": "area_pop_pct_access_500m_large_public_green_space_score",
    "land_surface_temperature": "area_pop_urban_heat_land_surface_temp_c",
    "heat_vulnerability": "area_pop_pct_urban_heat_guhvi_class_5_most_vulnerable",
}
"""Each report map, by name, and the custom-area figure it shows when the project
reports by areas. Public transport falls back as the grid map does (the report's)."""

AREA_COPY_SLUGS: dict[str, str] = {AREA_MAPS["walkability"]: _WALKABILITY, **AREA_TWINS}
"""Custom-area slug → the slug whose catalog copy reads it: its region twin, else, for
the one twin-less figure the report maps, the grid walkability its map shows. The
figures the Areas panel may offer; a count, which would paint polygon size, is not one."""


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
    lineage = _lineage(ctx, kept_null_weights=False)
    for area_id, shares in _read_cell_shares(ctx, inputs, basis="people").items():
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
            lineage_json=dict(lineage),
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
    for area_id, shares in _read_cell_shares(ctx, inputs, basis="area").items():
        yield IndicatorResultRow(feature_id=area_id, value=len(shares))


@indicator(
    slug="area_sample_point_count",
    name="Sample points in each custom area",
    description=(
        "Sample points in the area or on its edge; a point on an edge two areas "
        "share is in both, so the areas' counts may sum to more than the city's."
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
        "Consolidated street intersections in each custom area: each point once; a "
        "point on an edge two areas share in one of them, by a seeded draw — in a "
        "file whose areas overlap, in every area that touches it (ADR 0021)."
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
    counts = _area_point_counts(inputs, points, crs)
    for area, count in zip(inputs["areas"], counts.tolist(), strict=True):
        yield IndicatorResultRow(feature_id=area.id, value=count)


@indicator(
    slug="area_green_cover_pct",
    name="Green cover per custom area",
    description=(
        "Percentage of the custom area's valid Sentinel-2 pixels whose annual mean "
        "NDVI is at least the green threshold (0.2 by default): 100 × the area's "
        "``green_share`` observation, measured on the pixels as the region's is "
        "(ADR 0021), so it is the custom-area twin of ``green_cover_pct``. An area no "
        "clear pixel saw has no value. Only in a project with green space enabled."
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
            feature_type_slug="custom_area",
            projection="values",
        ),
        "areas": _AREAS,
    },
)
def compute_area_green_cover(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    green = inputs["green"]
    ids = [area.id for area in inputs["areas"] if area.id in green]
    return _percent({i: green[i] for i in ids})


_REGISTERED = (
    *register_from_table(_WEIGHTED, _build_weighted, module=__name__),
    *register_from_table(_Z_COMPONENTS, _build_z_weighted, module=__name__),
    *register_from_table(_POINT_MEANS, _build_point_mean, module=__name__),
    *register_from_table(_AREA_RATIOS, _build_ratio, module=__name__),
    *register_from_table(_DEST_COUNTS, _build_dest_count, module=__name__),
)


__all__ = [
    "ADDS_UP_RELATIVE_TOLERANCE",
    "AREA_COPY_SLUGS",
    "AREA_MAPS",
    "AREA_TWINS",
    "AreasShortfall",
    "areas_add_up",
    "areas_population",
    "areas_shortfall",
    "area_slug",
    "compute_area_grid_cell_count",
    "compute_area_intersection_count",
    "compute_area_population",
    "compute_area_sample_point_count",
    "compute_area_sqkm",
]
