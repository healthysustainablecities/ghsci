"""Tier 2 — the city's sample-point count as legacy GHSCI sums it (``region_sample_points``, S4.5).

Legacy (``_12_aggregation``) joins each sample point to its grid cell, keeps the cells of the grid
summary (a tenth of their area inside the region, and a sample point) and sets the city's
``urban_sample_point_count`` to ``gdf_grid['urban_sample_point_count'].sum()``. A point in a cell
with less than a tenth inside is not counted. ghsci counted the points inside the region's polygon.
The grid's own ``grid_sample_point_count`` has a row for exactly the cells the analysis keeps.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg

from ghsci.indicators import indicator_registry
from ghsci.indicators.builtins.city_profile import (
    urban_sample_point_count as compute_urban_sample_point_count,  # named by slug
)
from ghsci.indicators.idl import IndicatorResultInput
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.region import REGION_SOURCE_RECORD_REF
from tests.unit.test_indicator_covariates import _feat, _points

pytestmark = pytest.mark.unit

REGION = _feat(
    "region",
    sg.box(0.0, 0.0, 100.0, 100.0),
    source_record_ref=REGION_SOURCE_RECORD_REF,
)
SENTINEL = _feat("network", sg.box(-1, -1, 1, 1), attrs={"target_crs": "EPSG:4326"})
#: three points inside the region polygon, one outside it
POINTS = _points(
    [_feat("sample_point", sg.Point(10, 10)) for _ in range(3)]
    + [_feat("sample_point", sg.Point(500, 500))]
)
#: the grid's counts in the cells the analysis keeps, empty cells included: 7 + 0 + 5
GRID_COUNT = {uuid4(): 7, uuid4(): 0, uuid4(): 5}


def _ctx(version: str) -> Any:
    return SimpleNamespace(
        methodology=resolve_methodology(version), shared_artifacts=None
    )


def _inputs(**extra: Any) -> dict[str, Any]:
    return {
        "region": [REGION],
        "network": [SENTINEL],
        "sample_points": POINTS,
        "grid_count": GRID_COUNT,
        **extra,
    }


def _count(version: str | None, inputs: dict[str, Any] | None = None) -> Any:
    ctx = None if version is None else _ctx(version)
    return list(compute_urban_sample_point_count(ctx, inputs or _inputs(), None))


def test_legacy_sums_the_grids_counts_and_the_others_count_the_points_in_the_polygon() -> (
    None
):
    (own,) = _count("legacy_v0")
    assert own.value == 3 and own.lineage_json == {"clip": "unbuffered_analysis_region"}
    assert _count("v1")[0].value == 3
    assert _count(None)[0].value == 3
    (legacy,) = _count("legacy_v4_16")
    assert legacy.value == 12
    assert legacy.feature_id == REGION.id
    assert legacy.lineage_json == {"clip": "analysed_grid_cells", "cells": 3}


def test_the_sum_needs_neither_the_network_nor_the_sample_points() -> None:
    inputs = _inputs(network=[], sample_points=_points([]))
    assert _count("legacy_v4_16", inputs)[0].value == 12
    assert _count("legacy_v0", inputs) == []


def test_without_the_grids_counts_the_polygon_count_stands_and_says_so() -> None:
    """A project that disabled ``grid_sample_point_count`` (the input is optional)."""
    for missing in ({}, None):
        (row,) = _count("legacy_v4_16", _inputs(grid_count=missing))
        assert row.value == 3
        assert row.lineage_json == {"clip": "unbuffered_analysis_region"}


def test_an_empty_grid_is_zero_cells_and_not_a_count_of_zero() -> None:
    """No row of the grid is no cell kept: nothing to sum, so the polygon count."""
    assert _count("legacy_v4_16", _inputs(grid_count={}))[0].value == 3


def test_a_cell_with_no_sample_point_adds_nothing() -> None:
    (row,) = _count("legacy_v4_16", _inputs(grid_count={uuid4(): 0, uuid4(): 0}))
    assert row.value == 0 and row.lineage_json["cells"] == 2


def test_the_spec_reads_the_grid_count_as_an_optional_value_map() -> None:
    spec = indicator_registry.get_spec("urban_sample_point_count")
    edge = spec.inputs["grid_count"]
    assert isinstance(edge, IndicatorResultInput)
    assert (
        edge.dependency_indicator_slug,
        edge.projection,
        edge.required,
        edge.grouped_by,
    ) == ("grid_sample_point_count", "values", False, None)
    assert spec.computation_kind == "composite"
    # an upstream read without grouping is not an aggregate edge: the metric family
    # is still the sample-point count shared with the grid's
    assert spec.metric_family == "sample_point_count"


def test_only_legacy_v4_16_sums_the_grids_counts() -> None:
    assert {
        v: resolve_methodology(v).region_sample_points
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {"legacy_v0": "inside", "v1": "inside", "legacy_v4_16": "analysed_cells"}
