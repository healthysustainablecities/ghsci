"""Access views: the threshold, scoring and statistic chosen when the reader asks."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ghsci.indicators.access_views import (
    AccessView,
    Source,
    _as_stored,
    aggregate_view,
    cell_values,
    views_available,
)
from ghsci.indicators.builtins._kernels import element_wise_max
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.grid_accessibility import GridAccessibilityParams, _score
from ghsci.indicators.methodology import resolve_methodology
from ghsci.indicators.metrics import mixed_support

pytestmark = pytest.mark.unit

_SHARE = AccessView(threshold_m=500, scoring="binary", statistic="share_within")
_MEDIAN = AccessView(threshold_m=500, scoring="binary", statistic="median_distance")


def _one_group(view: AccessView, distances: dict[str, float | None]) -> float | None:
    """The view of one group whose cells all hold one person, wholly inside."""
    source = Source(distances, view.score_params(), 1500.0)
    [value] = aggregate_view(
        {"g": list(distances)},
        cell_values(view, [source], distances),
        dict.fromkeys(distances, 1.0),
        dict.fromkeys(distances, 1.0),
        view=view,
        horizon=1500.0,
        multiplier_attribute_key="analysis_region_overlap_fraction",
        keep_null_weights=False,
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
        {"g": ["a", "b"]},
        {"a": 100.0, "b": 900.0},
        {"a": 10.0, "b": 10.0},
        {"a": 1.0, "b": 0.5},
        view=_MEDIAN,
        horizon=1500.0,
        multiplier_attribute_key="analysis_region_overlap_fraction",
        keep_null_weights=False,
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


_OSM = {"a": 380.0, "b": 460.0, "c": None, "d": 700.0, "e": 120.0}
_GTFS = {"a": 420.0, "b": 300.0, "c": 440.0, "d": None, "e": 900.0}
_OSM_PARAMS = AccessScoreParams(scoring="soft_threshold", threshold_m=400, slope=5.0)
_GTFS_PARAMS = AccessScoreParams(scoring="binary", threshold_m=450)


def _kernel_pt_any() -> dict[str, float]:
    """``grid_access_pt_any`` on the representative point: the better of the two
    sources' grid scores, each at its own parameters."""
    scored = {
        alias: {
            fid: _score(d, GridAccessibilityParams(**params.model_dump()))
            if d is not None
            else 0.0
            for fid, d in distances.items()
        }
        for alias, distances, params in (
            ("osm", _OSM, _OSM_PARAMS),
            ("gtfs", _GTFS, _GTFS_PARAMS),
        )
    }
    best = element_wise_max(scored)  # type: ignore[arg-type]
    return dict(zip(best.feature_ids, best.values, strict=True))


def test_pt_any_published_is_the_kernels_better_source_at_each_own_params() -> None:
    nearest = {
        fid: min((d for d in (_OSM[fid], _GTFS[fid]) if d is not None), default=None)
        for fid in _OSM
    }
    view = AccessView(
        threshold_m=400,
        scoring="soft_threshold",
        slope=5.0,
        statistic="share_within",
    )
    sources = [
        Source(_OSM, _OSM_PARAMS, 1500.0),
        Source(_GTFS, _GTFS_PARAMS, 1500.0),
    ]
    published = cell_values(view, sources, nearest, published=True)
    assert published == _kernel_pt_any()
    # At the reader's own parameters both sources take them: the nearer one wins,
    # which is not the published figure when GTFS has its own.
    chosen = cell_values(view, sources, nearest)
    assert chosen == cell_values(view, [Source(nearest, _OSM_PARAMS, 1500.0)], nearest)
    assert chosen != published


def test_the_client_cannot_ask_for_the_published_method() -> None:
    """Published-ness is the caller's argument, never a view field."""
    with pytest.raises(ValidationError):
        AccessView.model_validate(
            {
                "threshold_m": 800,
                "scoring": "binary",
                "statistic": "share_within",
                "published": True,
            }
        )


@pytest.mark.parametrize(
    "slug",
    ["pop_pct_access_500m_bar_score", "area_pop_pct_access_500m_bar_score"],
)
def test_a_group_without_a_figure_stays_none(slug: str) -> None:
    """A region or area with no people or no valued cell has no share: None, never
    NaN (which no JSON carries); the others are snapped as the writer stores them."""
    figures = _as_stored(_SHARE, slug, {"a": None, "b": 100.00000000000001, "c": 40.0})
    assert figures == {"a": None, "b": 100.0, "c": 40.0}
    assert _as_stored(_SHARE, slug, {"a": None}) == {"a": None}
