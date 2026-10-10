"""Tier 2 — how a region's population-weighted mean weighs its cells (``population_border_cells``,
``regional_mean_missing_cells``).

Legacy GHSCI (``calc_cities_pop_pct_indicators``) weighs a cell by all its people (``pop_est``), divides
by the people of EVERY cell of the grid summary, and gives NaN for a column with no value at all. ghsci's own
mean weighs a cell by the share of its people inside the region and divides by the people of the cells that have
a value. These tests pin the Python (scenario) path, the choice the resolver makes from the methodology and the
lineage a region row carries; the SQL path is pinned in the contract tier and the worker end to end in the
integration tier.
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
from ghsci.indicators.builtins._kernels import grouped_population_weighted_mean
from ghsci.indicators.builtins._rollups import _city_weighted_mean_kernel
from ghsci.indicators.idl import (
    FeatureAttributeInput,
    IndicatorResultInput,
    ObservationInput,
)
from ghsci.indicators.methodology import resolve_methodology
from ghsci.storage.errors import PreconditionFailedError

pytestmark = pytest.mark.unit

LEGACY = resolve_methodology("legacy_v4_16")
OWN = resolve_methodology("legacy_v0")


class _Row:
    def __init__(self, feature_id: Any, value: float | None) -> None:
        self.feature_id = feature_id
        self.value_numeric = value


def _mean(
    values: list[float | None],
    people: list[float | None],
    shares: list[float] | None = None,
    **kwargs: Any,
) -> dict[Any, float]:
    ids = [uuid4() for _ in values]
    region = uuid4()
    out = grouped_population_weighted_mean(
        {region: [_Row(i, v) for i, v in zip(ids, values, strict=True)]},
        {region: [_Row(i, p) for i, p in zip(ids, people, strict=True)]},
        None if shares is None else dict(zip(ids, shares, strict=True)),
        **kwargs,
    )
    return {row.feature_id: row.value for row in out}


def test_a_cell_without_a_value_is_left_out_of_both_sums_by_default() -> None:
    (got,) = _mean([10.0, None, 30.0], [100.0, 900.0, 300.0]).values()
    assert got == (10 * 100 + 30 * 300) / (100 + 300)


def test_a_cell_without_a_value_keeps_its_people_in_the_denominator_for_legacy() -> (
    None
):
    """Legacy: ``(pop_est * value).sum() / pop_est.sum()``; pandas skips the NaN in the sum."""
    (got,) = _mean(
        [10.0, None, 30.0], [100.0, 900.0, 300.0], keep_null_weights=True
    ).values()
    assert got == (10 * 100 + 30 * 300) / (100 + 900 + 300)
    (nonfinite,) = _mean(
        [10.0, float("nan"), float("inf")],
        [100.0, 900.0, 300.0],
        keep_null_weights=True,
    ).values()
    assert nonfinite == 10 * 100 / 1300


def test_a_column_with_no_value_at_all_has_no_mean() -> None:
    """Legacy: an all-NaN column gives NaN, not zero."""
    for keep in (False, True):
        assert _mean([None, None], [100.0, 200.0], keep_null_weights=keep) == {}


def test_a_valueless_cell_with_no_population_is_an_error_only_when_it_counts() -> None:
    assert _mean([10.0, None], [100.0, None])
    with pytest.raises(PreconditionFailedError):
        _mean([10.0, None], [100.0, None], keep_null_weights=True)


def test_the_share_of_a_border_cell_scales_its_weight_only_when_a_multiplier_is_given() -> (
    None
):
    shared = _mean([10.0, 20.0], [100.0, 200.0], [1.0, 0.5])
    whole = _mean([10.0, 20.0], [100.0, 200.0])
    assert next(iter(shared.values())) == (10 * 100 + 20 * 100) / 200
    assert next(iter(whole.values())) == (10 * 100 + 20 * 200) / 300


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
