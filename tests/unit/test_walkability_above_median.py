"""Tier 2 — walkability above the 25-city median (parity step S5.2).

Legacy GHSCI (global-indicators 08f9614e, ``ghsci.py:3223-3232``) reports
``evaluate_threshold_pct(grid, 'all_cities_walkability', '>', -0.447735)``: the
population share whose walkability is STRICTLY above the 25-city median.
"""

from __future__ import annotations

import pytest

from ghsci.indicators.builtins.composites import (
    all_cities_walkability_above_median,
    all_cities_walkability_below_median,
)
from ghsci.indicators.builtins.walkability_benchmark import load_25city_reference

pytestmark = pytest.mark.unit


def test_flags_strictly_above_the_25city_median() -> None:
    median = load_25city_reference().walkability_median
    assert median == -0.447735
    batch = all_cities_walkability_above_median(
        None, {"value": {"below": -1.0, "at": median, "above": -0.4477}}, None
    )
    assert dict(zip(batch.feature_ids, batch.values, strict=True)) == {
        "below": 0.0,
        "at": 0.0,
        "above": 100.0,
    }


def test_flags_strictly_below_the_25city_median() -> None:
    """Legacy's ``walkability_below_median_pct`` queries ``< -0.447735``: a cell at
    the median is in neither share."""
    median = load_25city_reference().walkability_median
    batch = all_cities_walkability_below_median(
        None, {"value": {"below": -1.0, "at": median, "above": -0.4477}}, None
    )
    assert dict(zip(batch.feature_ids, batch.values, strict=True)) == {
        "below": 100.0,
        "at": 0.0,
        "above": 0.0,
    }
