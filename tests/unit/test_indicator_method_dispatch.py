"""Tier 2 — the param-dispatched method branches added in the indicator
unification (Phase 0b). Each Family-1/3/4 kernel now selects its method from a
parameter (scoring / formula / reference / output); the defaults preserve the
current v2 (modern) behavior, and the opt-in branch reproduces the published /
legacy method. These tests exercise the OPT-IN branch directly so it's locked in
before Phase 1 flips the defaults.

``ctx`` is unused by these kernels, so ``None`` is passed.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators.builtins._kernels import aggregated_mean_passthrough
from ghsci.indicators.builtins._params import (
    AccessScoreParams,
    DailyLivingParams,
    WalkabilityParams,
)
from ghsci.indicators.builtins.access_scores import _score_kernel
from ghsci.indicators.builtins.composites import (
    sp_daily_living_score,
    sp_walkability_index,
)
from ghsci.indicators.idl import IndicatorResultBatch
from ghsci.indicators.methodology import resolve_methodology

CTX = SimpleNamespace(methodology=resolve_methodology("legacy_v0"))

A, B, C = uuid4(), uuid4(), uuid4()


def _values(out: Any) -> dict[Any, float]:
    if isinstance(out, IndicatorResultBatch):
        return dict(zip(out.feature_ids, out.values, strict=True))
    return {r.feature_id: r.value for r in out}


@pytest.mark.unit
def test_access_score_dispatches_binary_vs_soft() -> None:
    distances = {A: 100.0, B: 600.0, C: None}
    inputs = {"distance_m": distances}

    binary = _values(_score_kernel(CTX, inputs, AccessScoreParams(scoring="binary")))
    # Binary: 1 within 500 m, 0 beyond / unreachable.
    assert binary == {A: 1.0, B: 0.0, C: 0.0}

    soft = _values(
        _score_kernel(CTX, inputs, AccessScoreParams(scoring="soft_threshold"))
    )
    # Soft default (current): continuous; A above 0.5, B near 0.
    assert soft[A] > 0.5
    assert 0.0 <= soft[B] < 0.5
    assert soft != binary  # the dispatch actually changed the method


@pytest.mark.unit
def test_daily_living_dispatches_sum_vs_weighted_mean() -> None:
    inputs = {
        "fresh_food_market": {A: 1.0},
        "convenience": {A: 1.0},
        "pt_any": {A: 1.0},
        "public_open_space_any": {A: 1.0},
    }
    # sum: 3 binary components → 3.0 (public_open_space_any ignored).
    s = _values(sp_daily_living_score(CTX, inputs, DailyLivingParams(formula="sum")))
    assert s == {A: 3.0}

    # weighted_mean default (current): equal weights over 4 → 1.0.
    wm = _values(
        sp_daily_living_score(CTX, inputs, DailyLivingParams(formula="weighted_mean"))
    )
    assert wm == {A: 1.0}


@pytest.mark.unit
def test_daily_living_sum_ignores_open_space_input() -> None:
    # The sum branch must not read public_open_space_any (legacy = 3 components).
    inputs = {
        "fresh_food_market": {A: 1.0},
        "convenience": {A: 0.0},
        "pt_any": {A: 1.0},
        # public_open_space_any deliberately ABSENT — sum must still work.
    }
    s = _values(sp_daily_living_score(CTX, inputs, DailyLivingParams(formula="sum")))
    assert s == {A: 2.0}


@pytest.mark.unit
def test_walkability_within_city_needs_no_benchmark() -> None:
    # within_city path must NOT read inputs["benchmark"] — omit it entirely; a
    # KeyError would prove the dispatch wrongly took the benchmark branch.
    inputs = {
        "pop_density": {A: 1.0, B: 2.0, C: 3.0},
        "intersection_density": {A: 1.0, B: 2.0, C: 3.0},
        "daily_living": {A: 1.0, B: 2.0, C: 3.0},
    }
    rows = _values(
        sp_walkability_index(None, inputs, WalkabilityParams(reference="within_city"))
    )
    assert set(rows) == {A, B, C}
    # Symmetric inputs → the middle feature sits at the mean → z-sum ~ 0.
    assert math.isclose(rows[B], 0.0, abs_tol=1e-9)
    assert rows[A] < 0.0 < rows[C]


@pytest.mark.unit
def test_grid_aggregation_passes_the_mean_through_unscaled() -> None:
    """The passthrough never rescales: value scale is the upstream's own
    (the fused grid access kernels emit 0-100 themselves; density and
    walkability aggregate on their native scales)."""
    cell = uuid4()
    inputs = {"sp_scores": {cell: 0.5}}
    assert _values(aggregated_mean_passthrough(None, inputs, None)) == {cell: 0.5}
