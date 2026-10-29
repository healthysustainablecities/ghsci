"""Region-grain covariates — the city-level reporting fields that accompany the
headline indicators in the published GHSCI 1000-city outputs.

Scalar ``direct`` indicators at ``result_grain="region"``:

- ``pop_per_sqkm`` — analysis-region population / region area (people/km²).
- ``region_population`` — that coverage-weighted population total (people).
- ``region_area_sqkm`` — the region's geodesic area (km²).
- ``intersection_count`` — street intersections within the analysis region.
- ``intersections_per_sqkm`` — that count / region area.
- ``urban_sample_point_count`` — sample-point origins within the analysis region (under
  ``legacy_v4_16``: those in the grid cells the analysis keeps, the sum of
  ``grid_sample_point_count``).

Plus one ``result_grain="grid_cell"`` indicator, ``grid_sample_point_count`` — the
per-cell sample-point count (grid-grain twin of ``urban_sample_point_count``, sharing
its ``metric_family="sample_point_count"``), resolved from the materialised
``sample_point → grid_cell`` containment edge (no reprojection).

**Clip to the unbuffered analysis region.** The underlying features (network,
sample points, grid cells) are computed over the *buffered* acquisition region
for edge-effect fairness, but a covariate is a property of the **analysis**
region (legacy ``urban_study_region``). A flat count of all features would
wrongly include buffer-only ones, so each kernel resolves the unbuffered region
feature (``source_record_ref == REGION_SOURCE_RECORD_REF``) and clips:

- ``pop_per_sqkm`` iterates the **containment set** — the grid cells with an edge to
  the unbuffered region (same edge Family 5 uses) — and weights each one's
  ``population_total`` by its ``analysis_region_overlap_fraction`` (the share of its
  people the source pixels put inside the region). Membership excludes buffer-only
  cells; the fraction then apportions a boundary cell's *modelled* population rather
  than admitting or rejecting the whole cell. No geometric clip needed. Under a
  methodology whose ``population_border_cells`` is ``"whole"`` (``legacy_v4_16``)
  every contained cell counts whole instead, legacy GHSCI's rule. Driving the loop
  from the edges rather than from the observations is what
  lets a contained cell with a missing population be *seen*, and refused, instead of
  silently dropping out of the sum.
- ``intersection_count`` / ``intersections_per_sqkm`` / ``urban_sample_point_count``
  reproject the unbuffered region polygon (EPSG:4326) into the network's metric
  CRS and count only nodes / sample points geometrically inside it
  (``FeatureInput`` grouping is unsupported — ``idl.py`` — so the clip is a
  kernel-side containment test). Legacy GHSCI does not count that way (``_04`` sums the
  per-cell counts of the cells that touch the region, ``ST_Intersects`` on the cells).
  Under ``legacy_v4_16`` the intersection pair counts as legacy does instead
  (``region_intersections="touching_cells"``): the points inside the cells that touch the
  region, each counted whole; the sample-point count likewise
  (``region_sample_points="analysed_cells"``).

Region area is geodesic (``pyproj.Geod`` over the WGS84 polygon), reusing the
``population_per_sqkm`` convention.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

import numpy as np
import shapely.geometry
import shapely.wkb
from pydantic import BaseModel, ConfigDict, PositiveFloat

from ghsci.indicators._artifact_cache import RunScopedArtifactCache
from ghsci.indicators._metric_labels import MetricLabel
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
from ghsci.indicators.builtins._accessibility_core import _reproject
from ghsci.indicators.builtins.accessibility import (
    _cell_polygons,
    _intersection_points,
    _intersection_rule,
    _routing_structures,
    cell_intersection_counts,
)
from ghsci.indicators.builtins.population_per_sqkm import cell_area_km2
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
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.spatial.network_io import (
    load_network_tables_from_feature,
    require_target_crs,
)

# Stamped on the analysis region by the region loader under ``planar_area``.
PLANAR_AREA_ATTRIBUTE = "planar_area_km2"
PLANAR_AREA_CRS_ATTRIBUTE = "planar_area_crs"
_GEODESIC_AREA_METHOD = "geodesic_area_via_pyproj_Geod_WGS84"

# Region features are canonical EPSG:4326 (per 06_CANONICAL_DATA_MODEL.md);
# reprojected into the network metric CRS for the node/sample-point clip.
# ``_CURATED_CRS`` is reused from the accessibility producer config.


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


def _region_area_rule(ctx: IndicatorContext | None) -> str:
    """The methodology's ``region_area`` (``"geodesic"`` without a context)."""
    return getattr(getattr(ctx, "methodology", None), "region_area", "geodesic")


def _region_intersections_rule(ctx: IndicatorContext | None) -> str:
    """The methodology's ``region_intersections`` (``"inside"`` without a context)."""
    return getattr(getattr(ctx, "methodology", None), "region_intersections", "inside")


def _region_area_km2(
    region_feat: Any, polygon: Any, region_area: str = "geodesic"
) -> tuple[float, dict[str, str]]:
    """``(area in km², the lineage that says how it was measured)`` of a region.

    ``"planar"`` reads the area the region loader stamped in the metric CRS
    (``planar_area_km2``, legacy's ``ST_Area(geom) / 10^6``); a region without one (stored
    before the methodology asked) is measured on the ellipsoid, and the lineage says so."""
    attrs = region_feat.attributes_json or {}
    if region_area == "planar" and attrs.get(PLANAR_AREA_ATTRIBUTE) is not None:
        return float(attrs[PLANAR_AREA_ATTRIBUTE]), {
            "method": "planar_area_in_metric_crs",
            "area_crs": str(attrs.get(PLANAR_AREA_CRS_ATTRIBUTE)),
        }
    return geodesic_area_km2(polygon), {"method": _GEODESIC_AREA_METHOD}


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

    ``None`` means no contained cells. Shared by ``pop_per_sqkm`` (÷ area) and
    ``region_population`` (as-is), so ``region_population == pop_per_sqkm ×
    region_area_sqkm`` holds by construction.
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


# ---- pop_per_sqkm ---------------------------------------------------


@indicator(
    slug="pop_per_sqkm",
    name="Regional population density",
    description=(
        "Analysis-region population density in people/km²: the sum of grid-cell "
        "population — each cell's population_total times its "
        "analysis_region_overlap_fraction, the share of its people that the source "
        "pixels put inside the region — divided by the region's geodesic area. The "
        "share assumes population is uniform only within a source pixel; it "
        "apportions the cell's modelled population, it does not locate residents."
    ),
    category="population",
    metric_family="population_density",
    version="1",
    computation_kind="direct",
    result_grain="region",
    value_type="numeric",
    unit="people_per_km2",
    valid_min=0.0,
    aggregation_method="weighted_mean",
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
def compute_pop_per_sqkm(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    region_feat = analysis_region(inputs["region"])
    if region_feat is None:
        return
    polygon = shapely.wkb.loads(bytes.fromhex(region_feat.geometry_wkb_hex))
    area_km2, area_lineage = _region_area_km2(
        region_feat, polygon, _region_area_rule(ctx)
    )
    if area_km2 <= 0:
        return
    border_cells = ctx.methodology.population_border_cells
    total = _region_population_total(inputs, region_feat, border_cells=border_cells)
    if total is None:
        return
    density = total / area_km2
    lineage: dict[str, str] = {
        **area_lineage,
        **population_boundary_lineage(border_cells),
    }
    if ctx.methodology.population_density_integer:
        # Legacy stores the density in an integer column; PostgreSQL's cast rounds
        # half to even, as Python's round does.
        density = float(round(density))
        lineage["rounding"] = "whole_number_half_to_even"
    yield IndicatorResultRow(
        feature_id=region_feat.id,
        value=density,
        quality_flag="ok",
        lineage_json=lineage,
    )


# ---- intersection_count / intersections_per_sqkm --------------------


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
    sentinel = next((f for f in inputs["network"] if f.type_slug == "network"), None)
    if sentinel is None:
        return None
    # The default consolidated covariate needs node coordinates only. Building
    # the rustworkx graph, edge STRtree, KDTree and node-id map here used to
    # scan/materialise the complete edge artifact for a region-level count,
    # then repeat that work for density. The table reader projects just
    # osmid/x/y/street_count and is content-cached across sibling indicators.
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


class _RegionCount(NamedTuple):
    region: Any
    intersections: int
    area_km2: float
    area_lineage: dict[str, str]
    count_lineage: dict[str, Any]


def _count_region_intersections(
    inputs: dict[str, Any],
    tolerance_m: float | None,
    shared_artifacts: RunScopedArtifactCache | None = None,
    intersection_candidates: str = "stored_street_count",
    region_area: str = "geodesic",
    region_intersections: str = "inside",
    exact_cell_bounds: bool = False,
) -> _RegionCount | None:
    """The unbuffered region's intersection count and area, or None.

    Derives the intersection locations (:func:`_network_intersection_points`), then
    counts them by ``region_intersections``:

    ``"inside"``: only the points inside the unbuffered analysis region — reproject the
    region polygon into the network metric CRS and count the points within it. This is
    the quantity the covariate claims to measure.

    ``"touching_cells"`` (``legacy_v4_16``): legacy GHSCI summed the per-grid-cell counts
    over every cell *intersecting* the study region, which also counts the intersections
    in the outside portion of a boundary cell, and a cell with a sliver inside. The cells
    are the region's containment set (``cell_overlap``), each counted as the grid
    indicator counts it (:func:`cell_intersection_counts`, ``st_contains``)."""
    region_feat = analysis_region(inputs["region"])
    if region_feat is None:
        return None
    polygon4326 = shapely.wkb.loads(bytes.fromhex(region_feat.geometry_wkb_hex))
    area_km2, area_lineage = _region_area_km2(region_feat, polygon4326, region_area)
    found = _network_intersection_points(
        inputs, tolerance_m, shared_artifacts, intersection_candidates
    )
    if found is None:
        return None
    points, network_crs = found
    if region_intersections == "touching_cells":
        touching = inputs["cell_overlap"].get(region_feat.id, {})
        cells = [cell for cell in inputs["grid_cells"] if cell.id in touching]
        polygons = _cell_polygons(
            cells,
            grid_cells_crs=_CURATED_CRS,
            network_crs=network_crs,
            exact_bounds=exact_cell_bounds,
        )
        count = int(cell_intersection_counts(points, polygons).sum())
        lineage: dict[str, Any] = {
            "intersections": "cells_touching_region",
            "cells": len(cells),
        }
    else:
        region_metric = _reproject(
            polygon4326, src_crs=_CURATED_CRS, dst_crs=network_crs
        )
        shapely.prepare(region_metric)
        count = int(
            np.count_nonzero(
                shapely.contains_xy(region_metric, points[:, 0], points[:, 1])
            )
        )
        lineage = {}
    return _RegionCount(region_feat, count, area_km2, area_lineage, lineage)


# The cells a regional count may need: the cells themselves and which touch the region.
_REGION_COUNT_CELL_INPUTS: dict[str, Any] = {
    "grid_cells": FeatureInput(feature_type_slug="grid_cell", projection="spatial"),
    "cell_overlap": FeatureAttributeInput(
        feature_type_slug="grid_cell",
        attribute_key=ANALYSIS_REGION_OVERLAP_ATTRIBUTE,
        grouped_by="region",
    ),
}


def _count_for(
    ctx: IndicatorContext | None, inputs: dict[str, Any], tolerance_m: float | None
) -> _RegionCount | None:
    """:func:`_count_region_intersections` under the context's methodology."""
    return _count_region_intersections(
        inputs,
        tolerance_m,
        None if ctx is None else ctx.shared_artifacts,
        _intersection_rule(ctx),
        _region_area_rule(ctx),
        _region_intersections_rule(ctx),
        getattr(getattr(ctx, "methodology", None), "cell_bounds", "footprint")
        == "lattice",
    )


@indicator(
    publication=MetricLabel(
        label="Street intersections",
        summary="Street intersections in the study area.",
        unit_label="intersections",
        topic="city_profile",
    ),
    slug="intersection_count",
    name="Regional intersection count",
    description=(
        "Count of street intersections (consolidated at the legacy 12 m "
        "tolerance by default) within the unbuffered analysis region; under "
        "legacy_v4_16, in the grid cells that touch it, each counted whole, as "
        "legacy GHSCI sums them."
    ),
    category="urban_form",
    version="1",
    computation_kind="direct",
    result_grain="region",
    value_type="numeric",
    unit="count",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "region": FeatureInput(feature_type_slug="region"),
        "network": FeatureInput(feature_type_slug="network"),
        **_REGION_COUNT_CELL_INPUTS,
    },
    parameters=IntersectionCountParams,
)
def compute_intersection_count(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: IntersectionCountParams,
) -> Iterable[IndicatorResultRow]:
    result = _count_for(ctx, inputs, params.intersection_count_tolerance_m)
    if result is None:
        return
    yield IndicatorResultRow(
        feature_id=result.region.id,
        value=result.intersections,
        quality_flag="ok",
        lineage_json={
            "intersection_count_tolerance_m": params.intersection_count_tolerance_m,
            **result.count_lineage,
        },
    )


@indicator(
    publication=MetricLabel(
        label="Street intersection density",
        summary="Street intersections per km² citywide.",
        unit_label="intersections per km²",
        topic="city_profile",
    ),
    slug="intersections_per_sqkm",
    name="Regional intersection density",
    description=(
        "Street-intersection density per km² within the unbuffered analysis "
        "region: intersection count (as counted above, which under legacy_v4_16 "
        "includes the parts of the border cells outside the region) / region area "
        "(geodesic, or planar in the project's metric CRS under a methodology that "
        "asks)."
    ),
    category="urban_form",
    version="1",
    computation_kind="direct",
    result_grain="region",
    value_type="numeric",
    unit="intersections_per_km2",
    valid_min=0.0,
    aggregation_method="weighted_mean",
    inputs={
        "region": FeatureInput(feature_type_slug="region"),
        "network": FeatureInput(feature_type_slug="network"),
        **_REGION_COUNT_CELL_INPUTS,
    },
    parameters=IntersectionCountParams,
)
def compute_intersections_per_sqkm(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: IntersectionCountParams,
) -> Iterable[IndicatorResultRow]:
    result = _count_for(ctx, inputs, params.intersection_count_tolerance_m)
    if result is None or result.area_km2 <= 0:
        return
    yield IndicatorResultRow(
        feature_id=result.region.id,
        value=result.intersections / result.area_km2,
        quality_flag="ok",
        lineage_json={
            "intersection_count_tolerance_m": params.intersection_count_tolerance_m,
            **result.area_lineage,
            **result.count_lineage,
        },
    )


# ---- grid_intersection_count / grid_intersections_per_sqkm ----------


def _grid_intersection_counts(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: IntersectionCountParams,
) -> tuple[list[Any], Any] | None:
    """``(grid_cells, intersections_in_each)`` or ``None`` without a network or a cell.

    The count the neighbourhood densities average (``cell_intersection_counts``:
    legacy ``ST_Contains``, boundary-exclusive), in the cell polygons they use —
    the exact lattice box under a methodology whose ``cell_bounds`` asks."""
    cells = list(inputs["grid_cells"])
    found = _network_intersection_points(
        inputs,
        params.intersection_count_tolerance_m,
        ctx.shared_artifacts,
        _intersection_rule(ctx),
    )
    if found is None or not cells:
        return None
    points, network_crs = found
    polygons = _cell_polygons(
        cells,
        grid_cells_crs=_CURATED_CRS,
        network_crs=network_crs,
        exact_bounds=ctx.methodology.cell_bounds == "lattice",
    )
    return cells, cell_intersection_counts(points, polygons)


_GRID_INTERSECTION_INPUTS: dict[str, Any] = {
    "grid_cells": FeatureInput(feature_type_slug="grid_cell", projection="spatial"),
    "network": FeatureInput(feature_type_slug="network"),
}


@indicator(
    slug="grid_intersection_count",
    name="Intersection count per grid cell",
    description=(
        "Number of consolidated street intersections inside each grid cell (legacy "
        "``intersection_count`` of the population grid) — the grid-grain twin of "
        "``intersection_count``. Cells with no intersection emit ``0``."
    ),
    category="urban_form",
    metric_family="intersection_count",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="count",
    valid_min=0.0,
    aggregation_method="sum",
    inputs=_GRID_INTERSECTION_INPUTS,
    parameters=IntersectionCountParams,
)
def compute_grid_intersection_count(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: IntersectionCountParams,
) -> IndicatorResultBatch:
    found = _grid_intersection_counts(ctx, inputs, params)
    if found is None:
        return IndicatorResultBatch(feature_ids=[], values=[])
    cells, counts = found
    return IndicatorResultBatch(
        feature_ids=[cell.id for cell in cells],
        values=counts.tolist(),
        lineage_json={
            "intersection_count_tolerance_m": params.intersection_count_tolerance_m
        },
    )


@indicator(
    slug="grid_intersections_per_sqkm",
    name="Intersection density per grid cell",
    description=(
        "Street-intersection density of each grid cell in intersections/km² (legacy "
        "``intersections_per_sqkm`` of the population grid): the cell's intersection "
        "count divided by its area — the grid-grain twin of ``intersections_per_sqkm``."
    ),
    category="urban_form",
    metric_family="intersections_per_sqkm",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="intersections_per_km2",
    valid_min=0.0,
    # Equal-area cells: a block's density is the plain mean of its cells' (as
    # ``population_per_sqkm``).
    aggregation_method="mean",
    inputs=_GRID_INTERSECTION_INPUTS,
    parameters=IntersectionCountParams,
)
def compute_grid_intersections_per_sqkm(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: IntersectionCountParams,
) -> IndicatorResultBatch:
    found = _grid_intersection_counts(ctx, inputs, params)
    if found is None:
        return IndicatorResultBatch(feature_ids=[], values=[])
    ids, values = [], []
    for cell, count in zip(*found, strict=True):
        area_km2 = cell_area_km2(cell)
        if area_km2 > 0:
            ids.append(cell.id)
            values.append(count / area_km2)
    return IndicatorResultBatch(
        feature_ids=ids,
        values=values,
        lineage_json={
            "intersection_count_tolerance_m": params.intersection_count_tolerance_m
        },
    )


# ---- urban_sample_point_count ---------------------------------------


@indicator(
    slug="urban_sample_point_count",
    name="Urban sample point count",
    description=(
        "Number of sample-point origins inside the unbuffered analysis region "
        "(legacy ``urban_sample_points``). Sample points generated across the "
        "buffered extent are clipped to the analysis region here. Under a "
        "methodology that asks, the sum of the grid's per-cell counts over the "
        "cells the analysis keeps (legacy's city figure)."
    ),
    category="urban_form",
    metric_family="sample_point_count",
    version="1",
    computation_kind="composite",
    result_grain="region",
    value_type="numeric",
    unit="count",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "region": FeatureInput(feature_type_slug="region"),
        "sample_points": FeatureInput(
            feature_type_slug="sample_point",
            projection="points",
            attribute_keys=SAMPLE_POINT_KEYS,
        ),
        "network": FeatureInput(feature_type_slug="network"),
        # The per-cell counts, which only the cells the analysis keeps have. Optional:
        # a project that disabled the grid count is counted by the region's polygon.
        "grid_count": IndicatorResultInput(
            dependency_indicator_slug="grid_sample_point_count",
            projection="values",
            required=False,
        ),
    },
)
def compute_urban_sample_point_count(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    region_feat = analysis_region(inputs["region"])
    if region_feat is None:
        return
    grid_count = inputs.get("grid_count") or {}
    if getattr(getattr(ctx, "methodology", None), "region_sample_points", "inside") == (
        "analysed_cells"
    ) and len(grid_count):
        yield IndicatorResultRow(
            feature_id=region_feat.id,
            value=int(sum(grid_count.values())),
            quality_flag="ok",
            lineage_json={"clip": "analysed_grid_cells", "cells": len(grid_count)},
        )
        return
    sentinel = next((f for f in inputs["network"] if f.type_slug == "network"), None)
    if sentinel is None:
        return
    # Sample points are stored in the network's metric CRS (the sample_point CRS
    # gotcha); read that CRS straight off the sentinel (no graph load needed) and
    # reproject the region polygon to match.
    net_crs = require_target_crs(sentinel.attributes_json)
    sample_points = inputs["sample_points"]
    if not len(sample_points):
        return
    polygon4326 = shapely.wkb.loads(bytes.fromhex(region_feat.geometry_wkb_hex))
    region_metric = _reproject(polygon4326, src_crs=_CURATED_CRS, dst_crs=net_crs)
    shapely.prepare(region_metric)
    count = int(
        np.count_nonzero(
            shapely.covers(
                region_metric, shapely.points(sample_points.x, sample_points.y)
            )
        )
    )
    yield IndicatorResultRow(
        feature_id=region_feat.id,
        value=count,
        quality_flag="ok",
        lineage_json={"clip": "unbuffered_analysis_region"},
    )


# ---- region_area_sqkm -----------------------------------------------


@indicator(
    publication=MetricLabel(
        label="City area",
        summary="Area of the study-area polygon, including any water inside it.",
        unit_label="km²",
        topic="city_profile",
    ),
    slug="region_area_sqkm",
    name="Regional area",
    description=(
        "Area of the unbuffered analysis region in km²: geodesic (``pyproj.Geod`` "
        "over the WGS84 polygon), or planar in the project's metric CRS under a "
        "methodology that asks (legacy ``Area (sqkm)``)."
    ),
    category="urban_form",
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
    polygon = shapely.wkb.loads(bytes.fromhex(region_feat.geometry_wkb_hex))
    area_km2, lineage = _region_area_km2(region_feat, polygon, _region_area_rule(ctx))
    if area_km2 <= 0:
        return
    yield IndicatorResultRow(
        feature_id=region_feat.id,
        value=area_km2,
        quality_flag="ok",
        lineage_json=lineage,
    )


# ---- region_population ----------------------------------------------


@indicator(
    publication=MetricLabel(
        label="City population",
        summary="People living inside the study area.",
        unit_label="people",
        topic="city_profile",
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
        "region_area_sqkm``."
    ),
    category="population",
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


# ---- grid_sample_point_count ----------------------------------------


@indicator(
    publication=MetricLabel(
        label="Analysis sample points",
        summary="Points the analysis measures from.",
        unit_label="sample points",
        topic="city_profile",
    ),
    slug="grid_sample_point_count",
    name="Sample point count per grid cell",
    description=(
        "Number of sample-point origins contained in each grid cell — the "
        "grid-grain twin of ``urban_sample_point_count``. Cells with no sample "
        "point emit ``0`` (they are not omitted)."
    ),
    category="urban_form",
    metric_family="sample_point_count",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="count",
    valid_min=0.0,
    aggregation_method="sum",
    inputs={
        "cells": FeatureInput(feature_type_slug="grid_cell", projection="ids"),
        "pts": FeatureInput(
            feature_type_slug="sample_point",
            grouped_by="grid_cell",
            aggregation="count",
        ),
    },
)
def compute_grid_sample_point_count(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> IndicatorResultBatch:
    # ``pts`` is a database-side count keyed only by
    # cells that HAVE sample points. Iterate the full cell set so empty cells emit 0.
    pts_by_cell = inputs["pts"]
    cell_ids = inputs["cells"]
    return IndicatorResultBatch(
        feature_ids=cell_ids,
        values=[pts_by_cell.get(cell_id, 0) for cell_id in cell_ids],
    )


__all__ = [
    "IntersectionCountParams",
    "compute_grid_intersection_count",
    "compute_grid_intersections_per_sqkm",
    "compute_grid_sample_point_count",
    "compute_intersection_count",
    "compute_intersections_per_sqkm",
    "compute_pop_per_sqkm",
    "compute_region_area_sqkm",
    "compute_region_population",
    "compute_urban_sample_point_count",
]
