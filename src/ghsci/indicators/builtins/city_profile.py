"""City profile — what an area is and what it holds, at grid-cell and region grain.

Every grid/region pair lives here, built from three kinds of declaration:

- **Area and population**: the cell's and the region's own area and population
  (legacy ``area_sqkm`` / ``pop_est`` of the grid, ``Area (sqkm)`` / ``Population
  estimate`` of the city), each with its methodology rules.
- **Point counts** (:data:`POINT_COUNTS`, one :class:`PointCount` factory): how many
  points of a kind an area holds — street intersections, sample points, and the
  destinations of every counted registry row (``destinations.COUNTED``). The factory
  supplies what the counts share (unit, range, aggregation, family, copy, owner);
  each row supplies its two count functions, because the legacy tool counted each
  kind its own way and the rows keep that (see each row).
- **Ratios** (:data:`RATIOS`, one :class:`Ratio` factory): one quantity per another
  at the same grain — people and intersections per km², destinations per km² and per
  km² per 10,000 residents. A ratio reads its numerator's and denominator's stored
  results, so the area and border-cell rules are written once, on the area and
  population indicators, and every density follows them.

**Clip to the unbuffered analysis region.** The underlying features are computed over
the *buffered* acquisition region for edge-effect fairness, but a region figure is a
property of the **analysis** region (legacy ``urban_study_region``), so each region
kernel resolves the unbuffered region (``analysis_region``) and clips to it:

- the population iterates the **containment set** — the grid cells with an edge to the
  region — and weights each cell's ``population_total`` by its
  ``analysis_region_overlap_fraction``; under a methodology whose
  ``population_border_cells`` is ``"whole"`` (``legacy_v4_16``) every contained cell
  counts whole, legacy GHSCI's rule. Driving the loop from the edges lets a contained
  cell with a missing population be *seen*, and refused, instead of silently dropping out;
- the counts reproject the region polygon into the network's metric CRS and test the
  points against it (``FeatureInput`` grouping is unsupported, ``idl.py``), with the
  legacy alternatives each row states.

Region area is geodesic (``pyproj.Geod`` over the WGS84 polygon), or planar in the
project's metric CRS under a methodology that asks (``region_area``).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal, NamedTuple

import numpy as np
from pydantic import BaseModel, ConfigDict, PositiveFloat

from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._metric_labels import MetricLabel, Topic
from ghsci.indicators._weights import (
    ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    effective_population_weight,
    population_boundary_lineage,
    validated_population_weight,
)
from ghsci.indicators.builtins._accessibility_config import (
    _CURATED_CRS,
    SAMPLE_POINT_KEYS,
)
from ghsci.indicators.builtins._factory import KernelBody, register_from_table
from ghsci.indicators.builtins._spatial_ops import (
    cell_area_km2,
    cell_intersection_counts,
    cell_polygons,
    count_in_polygon,
    lattice_cell_bounds,
    legacy_point_predicates,
    methodology_field,
    network_crs,
    network_sentinel,
    owned_counts,
    points_per_polygon,
    region_area_km2,
    region_in,
    region_polygon,
)
from ghsci.indicators.builtins.accessibility import (
    _intersection_points,
    _intersection_rule,
    _routing_structures,
)
from ghsci.indicators.builtins.destinations import (
    COUNTED,
    Destination,
    count_slug,
    grid_count_slug,
    per_sqkm_per_10kpop_slug,
    per_sqkm_slug,
)
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.loaders.builtins.region import analysis_region
from ghsci.spatial.geo import reproject_coordinates
from ghsci.spatial.network_io import load_network_tables_from_feature
from ghsci.storage.interfaces.feature import PointFeatures

# ---- area -----------------------------------------------------------------


def _grid_area_method(ctx: IndicatorContext) -> str:
    return (
        "planar_area_in_grid_crs"
        if ctx.methodology.cell_area == "planar"
        else "geodesic_area_via_pyproj_Geod_WGS84"
    )


@indicator(
    slug="grid_area_sqkm",
    name="Grid cell area",
    description=(
        "Area of each grid cell in km²: the cell's own area, planar in the grid's "
        "CRS under a methodology whose ``cell_area`` asks (legacy ``area_sqkm``), "
        "geodesic otherwise: the denominator of the grid-grain densities. Not the "
        "map reading of ``region_area_sqkm`` (the study-area polygon's area), so "
        "outside its family: a cell's area is the grid's own geometry, near-constant "
        "across cells, and a map of it says nothing about the place."
    ),
    category=Topic.CITY_PROFILE,
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="km2",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "cells": FeatureInput(feature_type_slug="grid_cell", projection="spatial"),
    },
)
def compute_grid_area_sqkm(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    method = _grid_area_method(ctx)
    for cell in inputs["cells"]:
        area = cell_area_km2(cell)
        if area > 0:
            yield IndicatorResultRow(
                feature_id=cell.id,
                value=area,
                quality_flag="ok",
                lineage_json={"method": method},
            )


@indicator(
    publication=MetricLabel(
        label="City area",
        summary="Area of the study-area polygon, including any water inside it.",
        unit_label="km²",
    ),
    slug="region_area_sqkm",
    name="Regional area",
    description=(
        "Area of the unbuffered analysis region in km²: geodesic (``pyproj.Geod`` "
        "over the WGS84 polygon), or planar in the project's metric CRS under a "
        "methodology that asks (legacy ``Area (sqkm)``)."
    ),
    category=Topic.CITY_PROFILE,
    version="1",
    computation_kind="direct",
    result_grain="region",
    value_type="numeric",
    unit="km2",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "region": FeatureInput(feature_type_slug="region"),
    },
)
def compute_region_area_sqkm(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    region_feat = analysis_region(inputs["region"])
    if region_feat is None:
        return
    area_km2, lineage = region_area_km2(
        region_feat,
        region_polygon(region_feat),
        methodology_field(ctx, "region_area", "geodesic"),
    )
    if area_km2 <= 0:
        return
    yield IndicatorResultRow(
        feature_id=region_feat.id,
        value=area_km2,
        quality_flag="ok",
        lineage_json=lineage,
    )


# ---- population -----------------------------------------------------------


@indicator(
    slug="grid_population",
    name="Grid cell population",
    description=(
        "Modelled population of each grid cell: its ``population_total`` "
        "observation (legacy ``pop_est``). The grid-grain twin of "
        "``region_population``; a cell with no population observation is omitted."
    ),
    category=Topic.CITY_PROFILE,
    metric_family="region_population",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="people",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "pop": ObservationInput(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
            projection="values",
        ),
    },
)
def compute_grid_population(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> IndicatorResultBatch:
    # ``projection="values"`` already dropped the NULLs in SQL.
    return IndicatorResultBatch(
        feature_ids=list(inputs["pop"]),
        values=list(inputs["pop"].values()),
        lineage_json={"observation_attribute_key": "population_total"},
    )


def _region_population_total(
    inputs: dict[str, Any], region_feat: Any, *, border_cells: str
) -> float | None:
    """Population inside the unbuffered analysis region, or ``None``.

    Iterate the CONTAINMENT SET (``cell_overlap``, grouped_by="region"), not the
    observations: membership comes from the edges — every grid cell with an edge into
    this region, including cells whose ``population_total`` is missing or was removed by
    a scenario — and each cell's population is apportioned by its
    ``analysis_region_overlap_fraction``. Driving the loop from the edges lets a
    contained cell with a missing population be *seen* and refused (``effective_
    population_weight`` RAISES — missing is not zero) instead of silently dropping out.

    ``border_cells`` is the methodology's ``population_border_cells``. Under
    ``"whole"`` a contained cell (any overlap) counts with all its people, as legacy
    GHSCI's "Population estimate" sums every cell that touches the region; its
    missing population still raises.

    ``None`` means no contained cells.
    """
    overlap_by_cell = inputs["cell_overlap"].get(region_feat.id, {})
    if not overlap_by_cell:
        return None
    pop_by_cell = inputs["pop"]
    context = f"region population total, region_id={region_feat.id!r}"
    if border_cells == "whole":
        # Every cell in the containment set touches the region (its edge comes from
        # a positive AREA share), so legacy counts it whole, even when its pixels put
        # none of its people inside (a population share of 0).
        return sum(
            validated_population_weight(
                pop_by_cell.get(cell_id), feature_id=cell_id, context=context
            )
            for cell_id in overlap_by_cell
        )
    return sum(
        effective_population_weight(
            pop_by_cell.get(cell_id),
            fraction,
            feature_id=cell_id,
            context=context,
        )
        for cell_id, fraction in overlap_by_cell.items()
    )


@indicator(
    publication=MetricLabel(
        label="City population",
        summary="People living inside the study area.",
        unit_label="people",
    ),
    slug="region_population",
    name="Regional population estimate",
    description=(
        "Modelled population inside the unbuffered analysis region: the sum of "
        "grid-cell ``population_total`` — each cell's population times its "
        "``analysis_region_overlap_fraction``, the share of its people that the "
        "source pixels put inside the region — so a boundary cell contributes only "
        "the people who live inside the region, and the total is the same at every "
        "grid grain (legacy ``Population estimate``). Equals ``pop_per_sqkm × "
        "region_area_sqkm``. The share assumes population is uniform only within a "
        "source pixel; it apportions the cell's modelled population, it does not "
        "locate residents."
    ),
    category=Topic.CITY_PROFILE,
    version="1",
    computation_kind="direct",
    result_grain="region",
    value_type="numeric",
    unit="people",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "region": FeatureInput(feature_type_slug="region"),
        "pop": ObservationInput(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
            projection="values_with_nulls",
        ),
        "cell_overlap": FeatureAttributeInput(
            feature_type_slug="grid_cell",
            attribute_key=ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
            grouped_by="region",
        ),
    },
)
def compute_region_population(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    region_feat = analysis_region(inputs["region"])
    if region_feat is None:
        return
    border_cells = ctx.methodology.population_border_cells
    total = _region_population_total(inputs, region_feat, border_cells=border_cells)
    if total is None:
        return
    yield IndicatorResultRow(
        feature_id=region_feat.id,
        value=total,
        quality_flag="ok",
        lineage_json=population_boundary_lineage(border_cells),
    )


# ---- point counts: one factory -----------------------------------------------


class PointCount(NamedTuple):
    """One kind of point, counted per grid cell and in the analysis region.

    The factory (:func:`_build_count`) gives both members what every count shares
    (unit ``count``, ``valid_min=0``, aggregation ``sum``, the family tag and the
    copy on the owner grain); the row gives what differs, including the two count
    functions, because the legacy tool counted each kind of point its own way."""

    family: str
    """The metric family both members belong to."""
    category: Topic
    publication: MetricLabel
    owner: Literal["grid_cell", "region"]
    """The member that carries the publication."""
    grid_slug: str
    grid_name: str
    grid_description: str
    grid_inputs: dict[str, Any]
    grid_count: KernelBody
    region_slug: str
    region_name: str
    region_description: str
    region_inputs: dict[str, Any]
    region_count: KernelBody
    region_kind: Literal["direct", "composite"] = "direct"
    parameters: type[BaseModel] | None = None


class IntersectionCountParams(BaseModel):
    """Tolerance for the region intersection covariates.

    ``intersection_count_tolerance_m`` matches the density producer's default
    (legacy ``network.intersection_tolerance`` = 12 m → ``ox.consolidate_
    intersections`` cluster centroids counted directly, never snapped to
    nodes), so the covariate count matches the published reference. ``None``
    (opt-in) counts every degree≥3 node. Seeded from
    ``street_network.intersection_count_tolerance_m``; a per-slug
    ``indicators.overrides`` entry wins."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    intersection_count_tolerance_m: PositiveFloat | None = 12.0


def _network_intersection_points(
    inputs: dict[str, Any],
    tolerance_m: float | None,
    shared_artifacts: RunScopedArtifactCache | None,
    intersection_candidates: str,
) -> tuple[Any, str] | None:
    """``(points, network_crs)``: the intersection locations (an ``(n, 2)`` array) of
    the project's network and the metric CRS they are in, or ``None`` without a
    network. The shared ``_intersection_points`` (same tolerance the density producer
    uses — consolidated cluster centroids counted directly, legacy semantics, never
    snapped to nodes), so the region and per-cell counts and the densities agree."""
    sentinel = network_sentinel(inputs)
    if sentinel is None:
        return None
    # The default consolidated count needs node coordinates only; the table reader
    # projects just osmid/x/y/street_count and is content-cached across siblings.
    network = load_network_tables_from_feature(sentinel, shared_artifacts)
    rx_graph = None
    kdtree = None
    if tolerance_m is None:
        # Compatibility for opt-in degree counting and old artifacts whose
        # node table predates persisted street_count. This is not the default
        # production path.
        network, rx_graph, kdtree, _nid_to_idx, _edge_index = _routing_structures(
            sentinel,
            shared_artifacts,
        )
    points = _intersection_points(
        rx_graph=rx_graph,
        kdtree=kdtree,
        intersection_count_tolerance_m=tolerance_m,
        graph=network,
        shared_artifacts=shared_artifacts,
        intersection_candidates=intersection_candidates,
    )
    return points, network.target_crs


def _grid_intersections(
    ctx: IndicatorContext, inputs: dict[str, Any], params: IntersectionCountParams
) -> IndicatorResultBatch:
    """Consolidated intersections in each grid cell, in the cell polygons the
    neighbourhood densities use. One on a cell's edge is in one cell, drawn by
    :func:`one_owner` (ADR 0021); under ``grid_point_ownership ==
    "legacy_predicates"`` (legacy GHSCI 4.16, the population grid's
    ``intersection_count``) ``ST_Contains``, boundary-exclusive, so it is in none.
    Cells with none emit ``0``."""
    cells = list(inputs["grid_cells"])
    found = _network_intersection_points(
        inputs,
        params.intersection_count_tolerance_m,
        ctx.shared_artifacts,
        _intersection_rule(ctx),
    )
    if found is None or not cells:
        return IndicatorResultBatch(feature_ids=[], values=[])
    points, crs = found
    polygons = cell_polygons(
        cells,
        grid_cells_crs=_CURATED_CRS,
        network_crs=crs,
        exact_bounds=lattice_cell_bounds(ctx),
    )
    if legacy_point_predicates(ctx):
        counts = cell_intersection_counts(points, polygons)
    else:
        counts = owned_counts(points, polygons)
    return IndicatorResultBatch(
        feature_ids=[cell.id for cell in cells],
        values=counts.tolist(),
        lineage_json={
            "intersection_count_tolerance_m": params.intersection_count_tolerance_m
        },
    )


def _region_intersections(
    ctx: IndicatorContext, inputs: dict[str, Any], params: IntersectionCountParams
) -> Iterable[IndicatorResultRow]:
    """Intersections in the unbuffered analysis region, its boundary included
    (``covers``), as a custom area counts one on its edge, so areas that tile the
    region add up to it (ADR 0021).

    Under ``region_intersections="touching_cells"`` (``legacy_v4_16``) legacy GHSCI's
    figure instead: the per-cell counts summed over every cell *touching* the region
    (its containment set, ``cell_overlap``), each counted as the grid count counts it,
    which also counts the outside part of a boundary cell. It is a recount over those
    cells, never a sum of the stored grid results: the analysed grid leaves out cells
    with less than a tenth inside under that methodology, and legacy counts them."""
    region_feat = analysis_region(inputs["region"])
    if region_feat is None:
        return
    tolerance = params.intersection_count_tolerance_m
    found = _network_intersection_points(
        inputs,
        tolerance,
        None if ctx is None else ctx.shared_artifacts,
        _intersection_rule(ctx),
    )
    if found is None:
        return
    points, crs = found
    lineage: dict[str, Any] = {"intersection_count_tolerance_m": tolerance}
    if methodology_field(ctx, "region_intersections", "inside") == "touching_cells":
        touching = inputs["cell_overlap"].get(region_feat.id, {})
        cells = [cell for cell in inputs["grid_cells"] if cell.id in touching]
        polygons = cell_polygons(
            cells,
            grid_cells_crs=_CURATED_CRS,
            network_crs=crs,
            exact_bounds=lattice_cell_bounds(ctx),
        )
        count = int(cell_intersection_counts(points, polygons).sum())
        lineage |= {"intersections": "cells_touching_region", "cells": len(cells)}
    else:
        count = count_in_polygon(
            region_in(region_feat, crs),
            points[:, 0],
            points[:, 1],
            predicate="covers",
        )
    yield IndicatorResultRow(
        feature_id=region_feat.id, value=count, quality_flag="ok", lineage_json=lineage
    )


def _grid_sample_points(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> IndicatorResultBatch:
    """Sample points per grid cell, by the containment edges the sample-point loader
    wrote (a database count). ``pts`` holds only cells that HAVE sample points, so the
    full cell set is iterated: an empty cell emits 0."""
    pts_by_cell = inputs["pts"]
    cell_ids = inputs["cells"]
    return IndicatorResultBatch(
        feature_ids=cell_ids,
        values=[pts_by_cell.get(cell_id, 0) for cell_id in cell_ids],
    )


def _region_sample_points(
    ctx: IndicatorContext, inputs: dict[str, Any], params: Any
) -> Iterable[IndicatorResultRow]:
    """Sample points inside the unbuffered analysis region (``covers``). Under
    ``region_sample_points="analysed_cells"`` the sum of the grid's per-cell counts
    over the cells the analysis keeps, legacy's city figure. No row without sample
    points."""
    region_feat = analysis_region(inputs["region"])
    if region_feat is None:
        return
    grid_count = inputs.get("grid_count") or {}
    if methodology_field(ctx, "region_sample_points", "inside") == (
        "analysed_cells"
    ) and len(grid_count):
        yield IndicatorResultRow(
            feature_id=region_feat.id,
            value=int(sum(grid_count.values())),
            quality_flag="ok",
            lineage_json={"clip": "analysed_grid_cells", "cells": len(grid_count)},
        )
        return
    crs = network_crs(inputs)
    if crs is None:
        return
    # Sample points are stored in the network's metric CRS (the sample_point CRS
    # gotcha), so the region polygon is reprojected to match.
    sample_points = inputs["sample_points"]
    if not len(sample_points):
        return
    count = count_in_polygon(
        region_in(region_feat, crs),
        sample_points.x,
        sample_points.y,
        predicate="covers",
    )
    yield IndicatorResultRow(
        feature_id=region_feat.id,
        value=count,
        quality_flag="ok",
        lineage_json={"clip": "unbuffered_analysis_region"},
    )


def _destination_points(pois: PointFeatures, category_id: str, crs: str) -> Any:
    """The ``(n, 2)`` coordinates of one POI category's destinations, in ``crs``."""
    mask = np.asarray(pois.attributes["category_id"], dtype=object) == category_id
    x, y = reproject_coordinates(
        np.asarray(pois.x)[mask],
        np.asarray(pois.y)[mask],
        src_crs=_CURATED_CRS,
        dst_crs=crs,
    )
    return np.column_stack([x, y])


def _grid_destinations(category_id: str) -> KernelBody:
    def count(
        ctx: IndicatorContext, inputs: dict[str, Any], _params: Any
    ) -> IndicatorResultBatch:
        """Destinations in each grid cell, a point on a cell's edge counted in one
        cell that covers it, drawn by a fixed-seed hash of its coordinates
        (:func:`one_owner`, ADR 0021); under ``legacy_predicates`` in every cell it touches
        (legacy ``ST_Intersects``). Cells with none emit 0."""
        cells = list(inputs["grid_cells"])
        crs = network_crs(inputs)
        if crs is None or not cells:
            return IndicatorResultBatch(feature_ids=[], values=[])
        polygons = cell_polygons(
            cells,
            grid_cells_crs=_CURATED_CRS,
            network_crs=crs,
            exact_bounds=lattice_cell_bounds(ctx),
        )
        points = _destination_points(inputs["destinations"], category_id, crs)
        if legacy_point_predicates(ctx):
            counts = points_per_polygon(points, polygons, predicate="intersects")
        else:
            counts = owned_counts(points, polygons)
        return IndicatorResultBatch(
            feature_ids=[cell.id for cell in cells], values=counts.tolist()
        )

    return count


def _region_destinations(category_id: str) -> KernelBody:
    def count(
        _ctx: IndicatorContext, inputs: dict[str, Any], _params: Any
    ) -> Iterable[IndicatorResultRow]:
        """Destinations inside the unbuffered analysis region, its boundary included
        (legacy ``ST_Intersects``); a category with none is a count of 0."""
        region_feat = analysis_region(inputs["region"])
        crs = network_crs(inputs)
        if region_feat is None or crs is None:
            return
        points = _destination_points(inputs["destinations"], category_id, crs)
        count = count_in_polygon(
            region_in(region_feat, crs),
            points[:, 0],
            points[:, 1],
            predicate="intersects",
        )
        yield IndicatorResultRow(
            feature_id=region_feat.id,
            value=count,
            quality_flag="ok",
            lineage_json={"clip": "unbuffered_analysis_region"},
        )

    return count


_GRID_CELLS = FeatureInput(feature_type_slug="grid_cell", projection="spatial")
_NETWORK = FeatureInput(feature_type_slug="network")
_REGION = FeatureInput(feature_type_slug="region")
_DESTINATION_POINTS = FeatureInput(
    feature_type_slug="poi", projection="points", attribute_keys=("category_id",)
)


def _destination_count(dest: Destination) -> PointCount:
    noun = str(dest.count_noun)
    things = noun.lower()
    region = count_slug(dest.key)
    return PointCount(
        family=region,
        category=Topic.DESTINATIONS,
        publication=MetricLabel(
            label=noun,
            summary=f"{noun} in the study area.",
            unit_label=things,
        ),
        owner="region",
        grid_slug=grid_count_slug(dest.key),
        grid_name=f"Destination count per grid cell: {things}",
        grid_description=(
            f"Number of {dest.criterion!r} destinations in each grid cell "
            "(legacy ``population_dest_summary``), a point on a cell's edge "
            "counted in one cell (every cell it touches under legacy_v4_16); "
            f"the grid-grain twin of {region!r}. "
            "Cells with none emit 0."
        ),
        grid_inputs={
            "grid_cells": _GRID_CELLS,
            "network": _NETWORK,
            "destinations": _DESTINATION_POINTS,
        },
        grid_count=_grid_destinations(dest.criterion),
        region_slug=region,
        region_name=f"Regional destination count: {things}",
        region_description=(
            f"Number of {dest.criterion!r} destinations inside the unbuffered "
            "analysis region, its boundary included (legacy "
            "``urban_dest_summary.count``)."
        ),
        region_inputs={
            "region": _REGION,
            "network": _NETWORK,
            "destinations": _DESTINATION_POINTS,
        },
        region_count=_region_destinations(dest.criterion),
    )


_REGION_CELL_OVERLAP = FeatureAttributeInput(
    feature_type_slug="grid_cell",
    attribute_key=ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
    grouped_by="region",
)

POINT_COUNTS: tuple[PointCount, ...] = (
    PointCount(
        family="intersection_count",
        category=Topic.CITY_PROFILE,
        publication=MetricLabel(
            label="Street intersections",
            summary="Street intersections in the study area.",
            unit_label="intersections",
        ),
        owner="region",
        grid_slug="grid_intersection_count",
        grid_name="Intersection count per grid cell",
        grid_description=(
            "Number of consolidated street intersections in each grid cell, one on a "
            "cell edge counted in one cell (legacy GHSCI 4.16: inside only, "
            "``ST_Contains``, legacy ``intersection_count`` of the population grid) — "
            "the grid-grain twin of ``intersection_count``. Cells with no "
            "intersection emit ``0``."
        ),
        grid_inputs={"grid_cells": _GRID_CELLS, "network": _NETWORK},
        grid_count=_grid_intersections,
        region_slug="intersection_count",
        region_name="Regional intersection count",
        region_description=(
            "Count of street intersections (consolidated at the legacy 12 m "
            "tolerance by default) within the unbuffered analysis region, its "
            "boundary included; under "
            "legacy_v4_16, in the grid cells that touch it, each counted whole, as "
            "legacy GHSCI sums them."
        ),
        region_inputs={
            "region": _REGION,
            "network": _NETWORK,
            "grid_cells": _GRID_CELLS,
            "cell_overlap": _REGION_CELL_OVERLAP,
        },
        region_count=_region_intersections,
        parameters=IntersectionCountParams,
    ),
    PointCount(
        family="sample_point_count",
        category=Topic.CITY_PROFILE,
        publication=MetricLabel(
            label="Analysis sample points",
            summary="Points the analysis measures from.",
            unit_label="sample points",
        ),
        owner="grid_cell",
        grid_slug="grid_sample_point_count",
        grid_name="Sample point count per grid cell",
        grid_description=(
            "Number of sample-point origins contained in each grid cell — the "
            "grid-grain twin of ``urban_sample_point_count``. Cells with no sample "
            "point emit ``0`` (they are not omitted)."
        ),
        grid_inputs={
            "cells": FeatureInput(feature_type_slug="grid_cell", projection="ids"),
            "pts": FeatureInput(
                feature_type_slug="sample_point",
                grouped_by="grid_cell",
                aggregation="count",
            ),
        },
        grid_count=_grid_sample_points,
        region_slug="urban_sample_point_count",
        region_name="Urban sample point count",
        region_description=(
            "Number of sample-point origins inside the unbuffered analysis region "
            "(legacy ``urban_sample_points``). Sample points generated across the "
            "buffered extent are clipped to the analysis region here. Under a "
            "methodology that asks, the sum of the grid's per-cell counts over the "
            "cells the analysis keeps (legacy's city figure)."
        ),
        region_inputs={
            "region": _REGION,
            "sample_points": FeatureInput(
                feature_type_slug="sample_point",
                projection="points",
                attribute_keys=SAMPLE_POINT_KEYS,
            ),
            "network": _NETWORK,
            # The per-cell counts, which only the cells the analysis keeps have.
            # Optional: a project that disabled the grid count is counted by the
            # region's polygon.
            "grid_count": IndicatorResultInput(
                dependency_indicator_slug="grid_sample_point_count",
                projection="values",
                required=False,
            ),
        },
        region_count=_region_sample_points,
        region_kind="composite",
    ),
    *(_destination_count(dest) for dest in COUNTED),
)


def _build_count(
    row: tuple[PointCount, Literal["grid_cell", "region"]],
) -> tuple[dict[str, Any], KernelBody]:
    count, grain = row
    grid = grain == "grid_cell"
    slug = count.grid_slug if grid else count.region_slug
    return dict(
        publication=count.publication if grain == count.owner else None,
        slug=slug,
        name=count.grid_name if grid else count.region_name,
        description=count.grid_description if grid else count.region_description,
        category=count.category,
        # The member whose slug is not the family key names it.
        metric_family=None if slug == count.family else count.family,
        version="1",
        computation_kind="direct" if grid else count.region_kind,
        result_grain=grain,
        value_type="numeric",
        unit="count",
        valid_min=0.0,
        aggregation_method="sum",
        inputs=count.grid_inputs if grid else count.region_inputs,
        parameters=count.parameters,
    ), count.grid_count if grid else count.region_count


# ---- ratios: one factory ------------------------------------------------------


class Ratio(NamedTuple):
    """One quantity per another at the same grain, read from their stored results:
    ``numerator / (denominator / scale)``, no row where the denominator is missing or
    not positive (and where the numerator is missing)."""

    slug: str
    name: str
    description: str
    grain: Literal["grid_cell", "region", "custom_area"]
    unit: str
    numerator: tuple[str, str]
    """``(input alias, slug)``."""
    denominator: tuple[str, str]
    category: Topic
    aggregation_method: Literal["mean", "weighted_mean"]
    scale: float = 1.0
    whole_number_rule: str | None = None
    """A methodology field that, when true, rounds the value to a whole number (half
    to even, as PostgreSQL's integer cast and Python's ``round``)."""
    family: str | None = None
    output_of: str | None = None
    publication: MetricLabel | None = None


def _ratio_kernel(ratio: Ratio) -> KernelBody:
    numerator, denominator = ratio.numerator[0], ratio.denominator[0]

    def kernel(
        ctx: IndicatorContext, inputs: dict[str, Any], _params: Any
    ) -> IndicatorResultBatch:
        whole = ratio.whole_number_rule is not None and bool(
            methodology_field(ctx, ratio.whole_number_rule, False)
        )
        bases = inputs[denominator]
        feature_ids: list[Any] = []
        values: list[float] = []
        for feature_id, value in inputs[numerator].items():
            base = bases.get(feature_id)
            if base is None or base <= 0:
                continue
            result = value / (base / ratio.scale)
            feature_ids.append(feature_id)
            values.append(float(round(result)) if whole else result)
        return IndicatorResultBatch(
            feature_ids=feature_ids,
            values=values,
            lineage_json={"rounding": "whole_number_half_to_even"} if whole else {},
        )

    return kernel


def _build_ratio(ratio: Ratio) -> tuple[dict[str, Any], KernelBody]:
    return dict(
        publication=ratio.publication,
        slug=ratio.slug,
        name=ratio.name,
        description=ratio.description,
        category=ratio.category,
        metric_family=ratio.family,
        output_of=ratio.output_of,
        version="1",
        computation_kind="composite",
        result_grain=ratio.grain,
        value_type="numeric",
        unit=ratio.unit,
        valid_min=0.0,
        aggregation_method=ratio.aggregation_method,
        inputs={
            alias: IndicatorResultInput(
                dependency_indicator_slug=slug, projection="values"
            )
            for alias, slug in (ratio.numerator, ratio.denominator)
        },
    ), _ratio_kernel(ratio)


def _destination_ratios(dest: Destination) -> tuple[Ratio, Ratio]:
    noun = str(dest.count_noun)
    things = noun.lower()
    count, per_sqkm = count_slug(dest.key), per_sqkm_slug(dest.key)
    return (
        Ratio(
            slug=per_sqkm,
            name=f"Regional destination density: {things}",
            description=(
                f"{count!r} over 'region_area_sqkm': destinations per km² of the "
                "analysis region (legacy ``urban_dest_summary.dest_per_sqkm``)."
            ),
            grain="region",
            unit="destinations_per_km2",
            numerator=("count", count),
            denominator=("area", "region_area_sqkm"),
            category=Topic.DESTINATIONS,
            aggregation_method="weighted_mean",
            output_of=count,
            publication=MetricLabel(
                label=f"{noun} per km²",
                summary=f"{noun} per km² of the study area.",
                unit_label=f"{things} per km²",
            ),
        ),
        Ratio(
            slug=per_sqkm_per_10kpop_slug(dest.key),
            name=f"Regional destination density per 10,000 residents: {things}",
            description=(
                f"{per_sqkm!r} over 'region_population' / 10,000: destinations per km² "
                "per 10,000 residents (legacy "
                "``urban_dest_summary.dest_per_sqkm_per_10kpop``)."
            ),
            grain="region",
            unit="destinations_per_km2_per_10k_people",
            numerator=("per_sqkm", per_sqkm),
            denominator=("population", "region_population"),
            scale=10_000.0,
            category=Topic.DESTINATIONS,
            aggregation_method="weighted_mean",
            output_of=count,
            publication=MetricLabel(
                label=f"{noun} per km² per 10,000 residents",
                summary=f"{noun} per km² for every 10,000 people living in the study area.",
                unit_label=f"{things} per km² per 10,000 people",
            ),
        ),
    )


RATIOS: tuple[Ratio, ...] = (
    Ratio(
        slug="population_per_sqkm",
        name="Population per square km",
        description=(
            "Population density per grid cell in people/km²: the cell's population "
            "(``grid_population``) over its area (``grid_area_sqkm``, geodesic, or "
            "planar under a methodology whose ``cell_area`` asks)."
        ),
        grain="grid_cell",
        unit="people_per_km2",
        numerator=("population", "grid_population"),
        denominator=("area", "grid_area_sqkm"),
        category=Topic.DENSITY,
        # A block of cells (a zoomed-out map tile) has the density of the block: its
        # people per km². The cells are equal-area (geodesic areas within 1e-5 inside a
        # city), so that is the plain mean of their densities.
        aggregation_method="mean",
        family="population_density",
        publication=MetricLabel(
            label="Population density",
            summary="People per km² in each place itself, not its surroundings.",
            unit_label="people per km²",
        ),
    ),
    Ratio(
        slug="pop_per_sqkm",
        name="Regional population density",
        description=(
            "Analysis-region population density in people/km²: ``region_population`` "
            "(each grid cell's population times its analysis_region_overlap_fraction, "
            "the share of its people the source pixels put inside the region) over "
            "``region_area_sqkm``. Under a methodology that asks, a whole number, as "
            "legacy stores it."
        ),
        grain="region",
        unit="people_per_km2",
        numerator=("population", "region_population"),
        denominator=("area", "region_area_sqkm"),
        category=Topic.DENSITY,
        aggregation_method="weighted_mean",
        whole_number_rule="population_density_integer",
        family="population_density",
    ),
    Ratio(
        slug="grid_intersections_per_sqkm",
        name="Intersection density per grid cell",
        description=(
            "Street-intersection density of each grid cell in intersections/km² (legacy "
            "``intersections_per_sqkm`` of the population grid): "
            "``grid_intersection_count`` over ``grid_area_sqkm`` — the grid-grain twin "
            "of ``intersections_per_sqkm``."
        ),
        grain="grid_cell",
        unit="intersections_per_km2",
        numerator=("count", "grid_intersection_count"),
        denominator=("area", "grid_area_sqkm"),
        category=Topic.CITY_PROFILE,
        # Equal-area cells: a block's density is the plain mean of its cells'.
        aggregation_method="mean",
        family="intersections_per_sqkm",
    ),
    Ratio(
        slug="intersections_per_sqkm",
        name="Regional intersection density",
        description=(
            "Street-intersection density per km² within the unbuffered analysis "
            "region: ``intersection_count`` (which under legacy_v4_16 includes the "
            "parts of the border cells outside the region) over ``region_area_sqkm``."
        ),
        grain="region",
        unit="intersections_per_km2",
        numerator=("count", "intersection_count"),
        denominator=("area", "region_area_sqkm"),
        category=Topic.CITY_PROFILE,
        aggregation_method="weighted_mean",
        publication=MetricLabel(
            label="Street intersection density",
            summary="Street intersections per km² citywide.",
            unit_label="intersections per km²",
        ),
    ),
    *(ratio for dest in COUNTED for ratio in _destination_ratios(dest)),
)


_REGISTERED = (
    *register_from_table(
        [(count, grain) for count in POINT_COUNTS for grain in ("grid_cell", "region")],
        _build_count,
        module=__name__,
    ),
    *register_from_table(RATIOS, _build_ratio, module=__name__),
)


__all__ = [
    "POINT_COUNTS",
    "RATIOS",
    "IntersectionCountParams",
    "PointCount",
    "Ratio",
    "compute_grid_area_sqkm",
    "compute_grid_population",
    "compute_region_area_sqkm",
    "compute_region_population",
]
