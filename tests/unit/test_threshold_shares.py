"""Tier 2 — the neighbourhood walking-threshold flags (parity step S5.3).

Legacy GHSCI (global-indicators 08f9614e, ``_utils.py:483-497``
``evaluate_threshold_pct``) reports ``round(100 * pop_est[query].sum() /
pop_est.sum(), 1)`` with the query ``field >= criteria``: a NaN cell fails the
query but keeps its population in the denominator. ghsci flags each cell 100 or
0 and takes the population-weighted regional mean, so a NaN cell must flag 0.
"""

from __future__ import annotations

import math

import pytest

from ghsci.indicators.builtins._kernels import threshold_flag
from ghsci.indicators.builtins.composites import (
    local_nh_intersection_density_meets_threshold,
    local_nh_population_density_meets_threshold,
)

pytestmark = pytest.mark.unit


def test_flag_follows_the_relationship_and_flags_nan_zero() -> None:
    rows = {"a": 5699.999, "b": 5700.0, "c": 9000.0, "d": math.nan, "e": None}
    batch = threshold_flag(rows, relationship=">=", criteria=5700.0)
    assert dict(zip(batch.feature_ids, batch.values, strict=True)) == {
        "a": 0.0,
        "b": 100.0,
        "c": 100.0,
        "d": 0.0,
        "e": 0.0,
    }
    strict = threshold_flag(rows, relationship=">", criteria=5700.0)
    assert strict.values[1] == 0.0


def test_flags_use_the_25city_thresholds() -> None:
    density = local_nh_population_density_meets_threshold(
        None, {"value": {"x": 5700.0, "y": 5699.0}}, None
    )
    assert density.values == [100.0, 0.0]
    intersections = local_nh_intersection_density_meets_threshold(
        None, {"value": {"x": 100.0, "y": 99.99}}, None
    )
    assert intersections.values == [100.0, 0.0]


def test_weighted_flag_mean_is_legacys_share() -> None:
    """The regional rollup's arithmetic on the flags equals legacy's share."""
    density = [3000.0, 5700.0, math.nan, 12000.0, 800.0]
    pop = [120.0, 80.5, 33.0, 410.25, 7.0]
    flags = threshold_flag(
        dict(enumerate(density)), relationship=">=", criteria=5700.0
    ).values
    weighted = sum(f * w for f, w in zip(flags, pop, strict=True)) / sum(pop)
    legacy = (
        100 * sum(w for d, w in zip(density, pop, strict=True) if d >= 5700) / sum(pop)
    )
    assert weighted == pytest.approx(legacy, rel=1e-15)
    assert round(weighted, 1) == round(legacy, 1)
