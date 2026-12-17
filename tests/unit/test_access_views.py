"""Access views: the threshold, scoring and statistic chosen when the reader asks."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.indicators.access_views import AccessView, aggregate_view, views_available
from ghsci.indicators.methodology import resolve_methodology
from ghsci.indicators.metrics import mixed_support

pytestmark = pytest.mark.unit

_SHARE = AccessView(threshold_m=500, scoring="binary", statistic="share_within")
_MEDIAN = AccessView(threshold_m=500, scoring="binary", statistic="median_distance")


def _one_group(view: AccessView, distances: dict[str, float | None]) -> float | None:
    """The view of one group whose cells all hold one person, wholly inside."""
    [value] = aggregate_view(
        view,
        distances,
        {"g": list(distances)},
        dict.fromkeys(distances, 1.0),
        dict.fromkeys(distances, 1.0),
        multiplier_key="analysis_region_overlap_fraction",
        keep_null_weights=False,
        horizon=1500.0,
    ).values()
    return value


def test_a_destination_exactly_at_the_threshold_counts() -> None:
    assert _one_group(_SHARE, {"a": 500.0, "b": 500.0000001}) == 50.0


def test_a_cell_with_no_destination_in_reach_counts_as_no_access() -> None:
    """Its distance is null; the published score gives it 0, in the denominator."""
    assert _one_group(_SHARE, {"a": 100.0, "b": None}) == 50.0


def test_the_median_beyond_the_horizon_is_none() -> None:
    assert _one_group(_MEDIAN, {"a": 100.0, "b": None, "c": None}) is None
    # Reached, but past the horizon by the origin's leg: still "> horizon".
    assert _one_group(_MEDIAN, {"a": 100.0, "b": 1500.5, "c": 1600.0}) is None
    assert _one_group(_MEDIAN, {"a": 100.0, "b": 700.0, "c": None}) == 700.0


def test_the_median_weighs_by_people_and_share() -> None:
    [value] = aggregate_view(
        _MEDIAN,
        {"a": 100.0, "b": 900.0},
        {"g": ["a", "b"]},
        {"a": 10.0, "b": 10.0},
        {"a": 1.0, "b": 0.5},
        multiplier_key="analysis_region_overlap_fraction",
        keep_null_weights=False,
        horizon=1500.0,
    ).values()
    assert value == 100.0


def test_the_soft_threshold_needs_a_slope_and_the_threshold_a_floor() -> None:
    with pytest.raises(ValidationError):
        AccessView(threshold_m=500, scoring="soft_threshold", statistic="share_within")
    with pytest.raises(ValidationError):
        AccessView(threshold_m=40, scoring="binary", statistic="share_within")


def test_a_threshold_past_the_horizon_is_refused() -> None:
    view = AccessView(threshold_m=2000, scoring="binary", statistic="share_within")
    with pytest.raises(ValueError, match="horizon"):
        _one_group(view, {"a": 100.0})


def test_views_are_available_only_on_the_representative_point() -> None:
    assert views_available(resolve_methodology("legacy_v0")) == (True, None)
    for version in ("legacy_v4_16", "v1"):
        policy = resolve_methodology(version)
        available, reason = views_available(policy)
        assert not available
        assert reason
        # One rule: the card's mixed-support note is on exactly when views are off.
        assert mixed_support(policy)
    assert not mixed_support(resolve_methodology("legacy_v0"))
