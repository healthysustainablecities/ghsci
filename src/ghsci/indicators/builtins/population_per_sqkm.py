"""``population_per_sqkm`` — first canonical indicator kernel.

Per ``docs/architecture/19_POPULATION_VERTICAL_SLICE.md`` "Indicator
result": this is the first end-to-end indicator the architecture's
data pipeline produces. It reads the per-grid_cell population
observation (written by ``RasterGridLoader``) and divides by the cell's
area: geodesic (computed via ``pyproj.Geod`` against the
``geometry_wkb_hex`` from ``RasterGridLoader``), or the planar area of the lattice
cell in the grid's CRS under a methodology that asks (``cell_area``).

**Kernel-only contract**: this module imports nothing from the
storage layer. The worker resolves all inputs and hands them to the
kernel as a dict; the kernel is pure functional code (no I/O,
deterministic for the same inputs). See
``10_INDICATOR_EXECUTION.md`` "Compute kernel contract".
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import shapely.wkb

from ghsci.indicators._metric_labels import MetricLabel
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultBatch,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.roi._geometry import geodesic_area_km2


def _area_method(ctx: IndicatorContext) -> str:
    return (
        "planar_area_in_grid_crs"
        if ctx.methodology.cell_area == "planar"
        else "geodesic_area_via_pyproj_Geod_WGS84"
    )


def cell_area_km2(cell: Any) -> float:
    """A grid cell's area in km². ``RasterGridLoader`` stashes ``area_km2`` on
    ``attributes_json`` at emit time (planar in the grid's CRS under a methodology
    whose ``cell_area`` asks, geodesic otherwise), so the kernel reads the cached
    value instead of paying a per-row ``Geod.geometry_area_perimeter`` call. Cells
    written by older loader versions (no cached area) fall back to the geodesic
    computation for parity."""
    cached = (cell.attributes_json or {}).get("area_km2")
    if cached is not None:
        return float(cached)
    return geodesic_area_km2(shapely.wkb.loads(bytes.fromhex(cell.geometry_wkb_hex)))


@indicator(
    publication=MetricLabel(
        label="Population density",
        summary="People per km² in each place itself, not its surroundings.",
        unit_label="people per km²",
        topic="density",
    ),
    slug="population_per_sqkm",
    name="Population per square km",
    description=(
        "Population density per grid cell in people/km²; "
        "population observations divided by the cell's geodesic area."
    ),
    category="population",
    metric_family="population_density",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="people_per_km2",
    valid_min=0.0,
    # A block of cells (a zoomed-out map tile) has the density of the block: its
    # people per km². The cells are equal-area (geodesic areas within 1e-5 inside a
    # city), so that is the plain mean of their densities. A population-weighted
    # mean is the density the average resident lives at, which is always at least
    # the block's and painted a block of one populated cell in four at 4x.
    aggregation_method="mean",
    inputs={
        "pop": ObservationInput(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
            # The kernel reads only (feature_id, value), so take the SQL
            # projection instead of materialising an ``ObservationRow`` per
            # grid cell (38,545 of them on the Turin project). ``"values"``
            # also applies the NULL filter in the WHERE clause, which is what
            # the kernel's own null skip did.
            projection="values",
        ),
        "cells": FeatureInput(feature_type_slug="grid_cell", projection="spatial"),
    },
)
def compute_population_per_sqkm(
    ctx: IndicatorContext,
    inputs: dict[str, Any],
    params: Any,
) -> Iterable[IndicatorResultRow]:
    """Yield one ``IndicatorResultRow`` per grid_cell that has both
    a population observation and a feature row.

    Cells with no observation are omitted (no
    ``quality_flag='null'`` row); the worker's fingerprint already
    captures which cells were absent. Cells with zero area are
    skipped (degenerate input — shouldn't happen but defensive).
    """
    # feature_id → area (km²); zero-area cells (degenerate input) are skipped.
    area_km2_by_feature = {
        cell.id: area for cell in inputs["cells"] if (area := cell_area_km2(cell)) > 0
    }

    # ``inputs["pop"]`` is dict[feature_id, value] from the projection
    # pushdown, so emission follows dict order rather than observation-row
    # order. Which cells are emitted and what they hold is unchanged — one row
    # per (non-null observation ∩ positive-area cell) either way — and the
    # result set carries no ordering.
    for feature_id, population in inputs["pop"].items():
        if population is None:
            # Unreachable under projection="values" (SQL filters NULLs); kept
            # so flipping the declaration to "values_with_nulls" cannot turn a
            # null population into a TypeError in the division below.
            continue
        cell_area = area_km2_by_feature.get(feature_id)
        if cell_area is None:
            # Observation references a cell whose feature row
            # wasn't resolved (retired between read passes). The
            # worker's input_fingerprint catches this, so a
            # downstream re-run will produce a consistent set.
            # Skip silently.
            continue
        density = population / cell_area
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=density,
            quality_flag="ok",
            lineage_json={
                "method": _area_method(ctx),
                "observation_attribute_key": "population_total",
            },
        )


@indicator(
    slug="grid_area_sqkm",
    name="Grid cell area",
    description=(
        "Area of each grid cell in km²: the cell's own area, planar in the grid's "
        "CRS under a methodology whose ``cell_area`` asks (legacy ``area_sqkm``), "
        "geodesic otherwise. The grid-grain twin of ``region_area_sqkm``."
    ),
    category="urban_form",
    metric_family="region_area_sqkm",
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
    method = _area_method(ctx)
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
    slug="grid_population",
    name="Grid cell population",
    description=(
        "Modelled population of each grid cell: its ``population_total`` "
        "observation (legacy ``pop_est``). The grid-grain twin of "
        "``region_population``; a cell with no population observation is omitted."
    ),
    category="population",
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


__all__ = [
    "cell_area_km2",
    "compute_grid_area_sqkm",
    "compute_grid_population",
    "compute_population_per_sqkm",
]
