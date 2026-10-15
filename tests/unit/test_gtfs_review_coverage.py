"""Tier 1 — the review of 2026-10-15, items 1, 5 and 6, on real gtfs-kit zips.

1. v1's coverage gate counts the days a stop has a departure INSIDE the window
   (TCQSM: frequency is service within the period), not any departure.
6. The share is taken over the requested dates inside the feed's calendar:
   dates past it are absence of data, not of service.
5. A stop whose times are all blank (allowed between timepoints) is counted and
   said, and v1 interpolates it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg

from ghsci.indicators.builtins._accessibility_config import DESTINATION_CATEGORIES
from ghsci.indicators.builtins.accessibility import _matches_predicate
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams
from tests.unit.test_gtfs_legacy_corrected import _feed, _line, _zipped

pytestmark = pytest.mark.unit

AREA = sg.box(-16, 27, -15, 29)
MON_TO_FRI = dict.fromkeys(["monday", "tuesday", "wednesday", "thursday", "friday"], 1)
WEEKEND = {"saturday": 0, "sunday": 0}


def _calendar(service: str, end: int = 20261231, **days: int) -> dict[str, Any]:
    flags = dict.fromkeys([*MON_TO_FRI, *WEEKEND], 0) | days
    return {"service_id": service, "start_date": 20260101, "end_date": end, **flags}


def _records(path: Path, **params: Any) -> dict[str, Any]:
    loader_params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(path)],
        representative_date="20260105",
        date_range=("20260105", "20260110"),
        **params,
    )
    return {
        r.raw_stop_id: r
        for r in GtfsLoader()._compute_one_feed(
            feed_path=path, params=loader_params, region_polygon=AREA
        )
    }


def test_v1_coverage_counts_only_days_with_service_in_the_window(
    tmp_path: Path,
) -> None:
    """Every weekday at 12:00 and 13:00 (outside 07:00-10:00), and on Monday only
    every 10 minutes from 07:00: frequent one day in five, not five in five."""
    week_trips, week_times = _line("w", ["S1", "S2"], [12 * 60, 13 * 60], service="WK")
    mon_trips, mon_times = _line(
        "m", ["S1", "S2"], [7 * 60 + 10 * k for k in range(10)], service="MON"
    )
    feed = _feed(
        week_trips + mon_trips,
        week_times + mon_times,
        calendar=[_calendar("WK", **MON_TO_FRI), _calendar("MON", monday=1)],
    )
    stop = _records(_zipped(feed, tmp_path / "f.zip"))["S1"]
    assert stop.headway_min == 10.0
    assert stop.service_coverage == pytest.approx(0.2)

    frequent = next(
        d for d in DESTINATION_CATEGORIES if d.predicate_kind == "headway_le"
    )
    feat = SimpleNamespace(
        attributes_json={
            "headway_min": stop.headway_min,
            "service_coverage": stop.service_coverage,
        }
    )
    assert _matches_predicate(feat, frequent, resolve_methodology("v1")) is False


def test_v1_coverage_leaves_out_dates_past_the_feeds_calendar(tmp_path: Path) -> None:
    """The feed ends on Wednesday 7 January; Monday to Wednesday are all served in
    the window, so the stop is covered, not three days in five."""
    trips, times = _line(
        "m", ["S1", "S2"], [7 * 60 + 10 * k for k in range(10)], service="W"
    )
    feed = _feed(trips, times, calendar=[_calendar("W", end=20260107, **MON_TO_FRI)])
    stop = _records(_zipped(feed, tmp_path / "f.zip"))["S1"]
    assert stop.service_coverage == pytest.approx(1.0)
    assert stop.dates_outside_feed_span == 2


def _with_an_untimed_middle_stop(tmp_path: Path) -> Path:
    trips, times = _line(
        "t", ["S1", "S2", "S3"], [7 * 60 + 10 * k for k in range(10)], service="W"
    )
    for row in times:
        if row["stop_id"] == "S2":
            row["departure_time"] = ""
    return _zipped(
        _feed(trips, times, calendar=[_calendar("W", **MON_TO_FRI)]), tmp_path / "f.zip"
    )


def test_a_stop_with_only_blank_times_is_counted_and_said(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = _with_an_untimed_middle_stop(tmp_path)
    loader = GtfsLoader()
    with caplog.at_level("WARNING"):
        params = GtfsLoaderParams(
            feature_type_id=str(uuid4()),
            feed_paths=[str(path)],
            representative_date="20260105",
        )
        stops = {
            r.raw_stop_id
            for r in loader._compute_one_feed(
                feed_path=path, params=params, region_polygon=AREA
            )
        }
    assert stops == {"S1", "S3"}
    assert loader.untimed_stops_in_area == 1
    assert (
        "stops in the study area with no departure time on any trip: 1" in caplog.text
    )
    assert set(_records(path, interpolate_stop_times=True)) == {"S1", "S2", "S3"}


def test_the_full_check_says_how_many_stops_have_no_times(tmp_path: Path) -> None:
    from ghsci.loaders.builtins._gtfs_check import full_check

    path = _with_an_untimed_middle_stop(tmp_path)
    params = GtfsLoaderParams(
        feature_type_id="check", feed_paths=[str(path)], representative_date="20260105"
    )
    assert full_check(path, AREA, params, dataset_id=None).untimed_stops_in_area == 1
