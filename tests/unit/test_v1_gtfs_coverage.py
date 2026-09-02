"""Methodology v1 GTFS service coverage: the per-date reduction reports how
much of the requested window a stop was served on, the frequent-service
predicate gates on it, and requested dates outside the feed's span are
counted rather than silently averaged over."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest

from ghsci.indicators.builtins._accessibility_config import DESTINATION_CATEGORIES
from ghsci.indicators.builtins.accessibility import _matches_predicate
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.gtfs import dates_outside_feed_span, reduce_stop_stats

pytestmark = pytest.mark.unit

V0 = resolve_methodology("legacy_v0")
V1 = resolve_methodology("v1")

_DATES = [f"202401{d:02d}" for d in range(1, 15)]  # 14 requested dates


def _per_date_stats(rows: list[tuple[str, str, float]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["stop_id", "date", "mean_headway"])


def test_reduction_keeps_the_v0_mean_and_adds_coverage_and_p85() -> None:
    # Stop A: daily 10-min service. Stop B: served 2 of 14 days at 10 min.
    rows = [("A", d, 10.0) for d in _DATES] + [
        ("B", _DATES[0], 10.0),
        ("B", _DATES[7], 10.0),
    ]
    out = reduce_stop_stats(_per_date_stats(rows), dates=_DATES, split_directions=False)
    by = out.set_index("stop_id")

    # v0 datum unchanged: both look equally frequent on the served-dates mean.
    assert by.loc["A", "mean_headway"] == 10.0
    assert by.loc["B", "mean_headway"] == 10.0
    # v1 adds what tells them apart.
    assert by.loc["A", "service_coverage"] == pytest.approx(1.0)
    assert by.loc["B", "service_coverage"] == pytest.approx(2 / 14)
    assert by.loc["A", "headway_p85"] == 10.0


def test_p85_reflects_bad_days_the_mean_hides() -> None:
    rows = [("A", d, 10.0) for d in _DATES[:12]] + [
        ("A", _DATES[12], 60.0),
        ("A", _DATES[13], 60.0),
    ]
    out = reduce_stop_stats(_per_date_stats(rows), dates=_DATES, split_directions=False)
    row = out.set_index("stop_id").loc["A"]
    assert row["mean_headway"] == pytest.approx(
        pd.Series([10.0] * 12 + [60.0] * 2).mean()
    )
    assert row["headway_p85"] == pytest.approx(
        pd.Series([10.0] * 12 + [60.0] * 2).quantile(0.85)
    )


def test_direction_split_takes_the_min_across_directions() -> None:
    stats = pd.DataFrame(
        [
            ("A", 0, _DATES[0], 12.0),
            ("A", 1, _DATES[0], 20.0),
            ("A", 0, _DATES[1], 12.0),
        ],
        columns=["stop_id", "direction_id", "date", "mean_headway"],
    )
    out = reduce_stop_stats(stats, dates=_DATES[:2], split_directions=True)
    row = out.set_index("stop_id").loc["A"]
    assert row["mean_headway"] == 12.0
    assert row["headway_p85"] == 12.0
    assert row["service_coverage"] == pytest.approx(1.0)


def test_single_date_reduction_has_full_coverage_and_p85_equal_to_mean() -> None:
    stats = pd.DataFrame([("A", 15.0)], columns=["stop_id", "mean_headway"])
    out = reduce_stop_stats(stats, dates=["20240101"], split_directions=False)
    row = out.set_index("stop_id").loc["A"]
    assert (row["mean_headway"], row["headway_p85"], row["service_coverage"]) == (
        15.0,
        15.0,
        1.0,
    )


def _pt_stop(**attrs: object) -> SimpleNamespace:
    return SimpleNamespace(type_slug="pt_stop", attributes_json=attrs)


def _headway_spec(criterion: str = "20"):
    for dest in DESTINATION_CATEGORIES:
        if dest.predicate_kind == "headway_le" and str(dest.criterion) == criterion:
            return dest
    raise AssertionError("no headway_le destination spec")


def test_v1_gates_frequent_service_on_coverage_v0_does_not() -> None:
    dest = _headway_spec("20")
    sparse = _pt_stop(headway_min=10.0, service_coverage=2 / 14)
    daily = _pt_stop(headway_min=10.0, service_coverage=1.0)
    slow = _pt_stop(headway_min=45.0, service_coverage=1.0)

    assert _matches_predicate(sparse, dest) is True  # policy-less == v0
    assert _matches_predicate(sparse, dest, V0) is True
    assert _matches_predicate(sparse, dest, V1) is False  # 0.14 < 0.8 gate
    assert _matches_predicate(daily, dest, V1) is True
    assert _matches_predicate(slow, dest, V1) is False  # headway still decides first


def test_a_record_without_coverage_passes_on_headway_and_is_not_invented() -> None:
    dest = _headway_spec("20")
    legacy_record = _pt_stop(headway_min=10.0)  # pre-coverage artifact
    assert _matches_predicate(legacy_record, dest, V1) is True


def test_dates_outside_feed_span_counts_against_calendar_and_exceptions() -> None:
    feed = SimpleNamespace(
        calendar=pd.DataFrame({"start_date": ["20240103"], "end_date": ["20240110"]}),
        calendar_dates=pd.DataFrame({"date": ["20240112"], "exception_type": [1]}),
    )
    # span = 03..12 → dates 01, 02, 13, 14 fall outside.
    assert dates_outside_feed_span(feed, _DATES) == 4
    assert (
        dates_outside_feed_span(
            SimpleNamespace(calendar=None, calendar_dates=None), _DATES
        )
        == 0
    )
