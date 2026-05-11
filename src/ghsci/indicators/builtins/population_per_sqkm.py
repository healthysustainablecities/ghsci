"""``population_per_sqkm`` — first canonical indicator kernel.

Per ``docs/architecture/19_POPULATION_VERTICAL_SLICE.md`` "Indicator
result": this is the first end-to-end indicator the architecture's
data pipeline produces. It reads the per-grid_cell population
observation (written by ``RasterGridLoader``) and divides by the cell's
geodesic area (computed via ``pyproj.Geod`` against the
``geometry_wkb_hex`` from ``GridLoader``).

**Kernel-only contract**: this module imports nothing from the
storage layer. The worker resolves all inputs and hands them to the
kernel as a dict; the kernel is pure functional code (no I/O,
deterministic for the same inputs). See
``10_INDICATOR_EXECUTION.md`` "Compute kernel contract".
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import shapely.wkb  # type: ignore[import-untyped]
from pyproj import Geod

from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    FeatureInput,
    IndicatorContext,
    IndicatorResultRow,
    ObservationInput,
)

_GEOD = Geod(ellps="WGS84")
"""Module-level Geod for accurate geodesic-area computation. WGS84
is the canonical CRS for v1 (per 06_CANONICAL_DATA_MODEL.md "CRS
invariant"); reusing one Geod is the standard pyproj pattern."""


@indicator(
    slug="population_per_sqkm",
    name="Population per square km",
    description=(
        "Population density per grid cell in people/km²; "
        "population observations divided by the cell's geodesic area."
    ),
    category="population",
    version="1",
    computation_kind="direct",
    result_grain="grid_cell",
    value_type="numeric",
    unit="people_per_km2",
    valid_min=0.0,
    aggregation_method="weighted_mean",
    inputs={
        "pop": ObservationInput(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
        ),
        "cells": FeatureInput(feature_type_slug="grid_cell"),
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
    # Build feature_id → area (km²) map. Per Slice 5 of the profiling
    # plan, ``RasterGridLoader`` now stashes ``area_km2`` on
    # ``attributes_json`` at emit time — the kernel reads the cached
    # value instead of paying a per-row ``Geod.geometry_area_perimeter``
    # call. Cells written by older loader versions (no cached area) fall
    # back to the geodesic computation for parity.
    area_km2_by_feature: dict[Any, float] = {}
    for cell in inputs["cells"]:
        cached = (cell.attributes_json or {}).get("area_km2")
        if cached is not None:
            area_km2 = float(cached)
        else:
            polygon = shapely.wkb.loads(bytes.fromhex(cell.geometry_wkb_hex))
            area_km2 = (
                abs(float(_GEOD.geometry_area_perimeter(polygon)[0])) / 1_000_000.0
            )
        if area_km2 > 0:
            area_km2_by_feature[cell.id] = area_km2

    for obs in inputs["pop"]:
        if obs.value_numeric is None:
            continue
        cell_area = area_km2_by_feature.get(obs.feature_id)
        if cell_area is None:
            # Observation references a cell whose feature row
            # wasn't resolved (retired between read passes). The
            # worker's input_fingerprint catches this, so a
            # downstream re-run will produce a consistent set.
            # Skip silently.
            continue
        density = obs.value_numeric / cell_area
        yield IndicatorResultRow(
            feature_id=obs.feature_id,
            value=density,
            quality_flag="ok",
            lineage_json={
                "method": "geodesic_area_via_pyproj_Geod_WGS84",
                "observation_attribute_key": "population_total",
            },
        )


__all__ = ["compute_population_per_sqkm"]
