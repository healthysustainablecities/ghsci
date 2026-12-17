"""Tier 2 — how a region's population-weighted mean weighs its cells (``population_border_cells``,
``regional_mean_missing_cells``).

Legacy GHSCI (``calc_cities_pop_pct_indicators``) weighs a cell by all its people (``pop_est``), divides
by the people of EVERY cell of the grid summary, and gives NaN for a column with no value at all. ghsci's own
mean weighs a cell by the share of its people inside the region and divides by the people of the cells that have
a value. These tests pin the choice the resolver makes from the methodology and the lineage a region row carries;
the mean itself is pinned in ``test_indicator_kernels.py`` and the worker end to end in the integration tier.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators._input_resolver import InputResolver, _keeps_null_weights
from ghsci.indicators._weights import (
    BOUNDARY_APPORTIONING_LINEAGE,
    population_boundary_lineage,
)
from ghsci.indicators.builtins._rollups import _city_weighted_mean_kernel
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit

LEGACY = resolve_methodology("legacy_v4_16")
OWN = resolve_methodology("legacy_v0")


# ---------------------------------------------------------------------------
# What the resolver takes from the methodology
# ---------------------------------------------------------------------------

SPEC = SimpleNamespace(
    slug="r",
    inputs={
        "cell_value": IndicatorResultInput(
            dependency_indicator_slug="g",
            grouped_by="region",
            aggregation="weighted_mean",
            weight_input="cell_population",
            weight_multiplier_input="cell_overlap",
        ),
        "cell_population": ObservationInput(
            attribute_key="population_total",
            feature_type_slug="grid_cell",
            grouped_by="region",
        ),
        "cell_overlap": FeatureAttributeInput(
            feature_type_slug="grid_cell",
            attribute_key="analysis_region_overlap_fraction",
        ),
    },
)


def _multiplier(policy: Any) -> str | None:
    resolver = InputResolver.__new__(InputResolver)
    return resolver._multiplier_source(  # noqa: SLF001
        SPEC, "cell_value", SPEC.inputs["cell_value"], policy=policy
    )


def test_border_cells_weigh_all_their_people_only_where_the_methodology_counts_them_whole() -> (
    None
):
    assert _multiplier(None) == "analysis_region_overlap_fraction"
    assert _multiplier(OWN) == "analysis_region_overlap_fraction"
    assert _multiplier(resolve_methodology("v1")) == "analysis_region_overlap_fraction"
    assert _multiplier(LEGACY) is None


def test_valueless_cells_keep_their_people_only_under_legacy() -> None:
    assert [
        _keeps_null_weights(p) for p in (None, OWN, resolve_methodology("v1"), LEGACY)
    ] == [
        False,
        False,
        False,
        True,
    ]


def test_only_legacy_v4_16_counts_border_cells_whole_and_valueless_cells_in_the_denominator() -> (
    None
):
    assert {
        v: (
            resolve_methodology(v).population_border_cells,
            resolve_methodology(v).regional_mean_missing_cells,
        )
        for v in ("legacy_v0", "v1", "legacy_v4_16")
    } == {
        "legacy_v0": ("share", "leave_out"),
        "v1": ("share", "leave_out"),
        "legacy_v4_16": ("whole", "count_weight"),
    }


# ---------------------------------------------------------------------------
# The row says how its people were counted
# ---------------------------------------------------------------------------


def _lineage(policy: Any) -> dict[str, Any]:
    region = uuid4()
    (row,) = list(
        _city_weighted_mean_kernel(
            SimpleNamespace(methodology=policy), {"cell_value": {region: 5.0}}, None
        )
    )
    return row.lineage_json


def test_a_region_row_says_how_its_cells_were_weighed() -> None:
    assert _lineage(OWN) == BOUNDARY_APPORTIONING_LINEAGE
    assert _lineage(LEGACY) == {
        "population_boundary_method": "whole_cells_touching_region",
        "boundary_allocation_assumption": "none_border_cells_counted_whole",
        "cells_without_a_value": "people_kept_in_the_denominator",
    }
    assert population_boundary_lineage("whole") == {
        "population_boundary_method": "whole_cells_touching_region",
        "boundary_allocation_assumption": "none_border_cells_counted_whole",
    }
