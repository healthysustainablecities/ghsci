"""Tier 2 — the share of residents with all three daily needs nearby: a food market, a
convenience store and a public transport stop, each within its walk."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from ghsci.indicators import builtins  # noqa: F401  (side-effect: registers builtins)
from ghsci.indicators.access_views import daily_needs_distances
from ghsci.indicators.builtins.access_scores import score_array
from ghsci.indicators.builtins.composites import sp_all_daily_needs
from ghsci.indicators.metrics import published_metrics

pytestmark = pytest.mark.unit


def _needs(
    food: dict[int, float], shop: dict[int, float], stop: dict[int, float]
) -> dict[Any, float]:
    batch = sp_all_daily_needs(
        SimpleNamespace(),
        {"fresh_food_market": food, "convenience": shop, "pt_any": stop},
        None,
    )
    return dict(zip(batch.feature_ids, batch.values, strict=True))


def test_a_point_counts_only_with_all_three() -> None:
    food, shop, stop = {1: 1.0, 2: 1.0}, {1: 1.0, 2: 0.0}, {1: 1.0, 2: 1.0}
    assert _needs(food, shop, stop) == {1: 100.0, 2: 0.0}


def test_a_need_met_nowhere_counts_as_not_met() -> None:
    """Under legacy_v4_16 a category out of every point's reach has no scores at all."""
    assert _needs({1: 1.0, 2: 1.0}, {}, {1: 1.0, 2: 1.0}) == {1: 0.0, 2: 0.0}


def test_it_says_what_the_longest_of_the_three_walks_says() -> None:
    food = np.array([100.0, 600.0, np.nan])
    shop = np.array([500.0, 90.0, 90.0])
    stop = np.array([20.0, 20.0, 20.0])
    longest = daily_needs_distances(food, shop, [stop])
    scores = [dict(enumerate(score_array(d, 500).tolist())) for d in (food, shop, stop)]
    assert list(_needs(*scores).values()) == [
        100.0 if d <= 500 else 0.0 for d in longest
    ]


def test_its_grains_and_its_topic() -> None:
    metric = next(m for m in published_metrics() if m.key == "sp_all_daily_needs")
    assert [g.slug for g in metric.grains] == [
        "pct_all_daily_needs",
        "pop_pct_all_daily_needs",
    ]
    assert (metric.label, metric.topic) == ("All daily needs nearby", "walkability")
