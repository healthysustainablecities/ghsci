"""Tier 1 — what a timetable's check on the settings page reads (plan GTFS-3).

d. A timetable that states days of its own is checked on them, so days its hours
   do not measure fail the check by name, as they fail the run.
e. The download id covers interpolation, which the methodology sets when the
   project does not: switching method checks the timetable again.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from shapely.geometry import box

from ghsci.api.errors import GtfsDaysInvalid
from ghsci.api.routes import gtfs as routes
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins._gtfs_days import RouteFilter
from ghsci.loaders.builtins._gtfs_fetch import GtfsFetchSpec
from ghsci.loaders.taxonomies.gtfs_vocab import DayOfWeek, TimeWindow
from tests.unit.test_gtfs_legacy_corrected import _feed, _line, _zipped

pytestmark = pytest.mark.unit

WEEKDAYS: tuple[DayOfWeek, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
)
# The stops of `_zipped`, in Las Palmas.
AREA = box(-15.44, 28.09, -15.42, 28.12)
# Two weeks of their own: early March and early June 2025 (Mondays).
MARCH = {"representative_date": "20250303", "date_range": ["20250303", "20250310"]}
JUNE = {"representative_date": "20250602", "date_range": ["20250602", "20250609"]}


def _project(
    entries: list[dict[str, Any]],
    *,
    window: TimeWindow = "weekday_am_peak",
    days: tuple[DayOfWeek, ...] = WEEKDAYS,
    interpolate: bool = False,
) -> routes._Project:
    hours = routes.GtfsHours(
        start="07:00:00", end="10:00:00", days=list(days), is_default=True
    )
    return routes._Project(
        area=AREA,
        entries=entries,
        window=window,
        days=days,
        hours=hours,
        default_hours=hours,
        headway_model="gtfs_kit",
        interpolate=interpolate,
        routes=RouteFilter.of(
            route_types=None,
            agency_ids=None,
            headway_model="gtfs_kit",
            extended_route_types="as_is",
        ),
        around=date(2025, 5, 5),
        link_queries={},
    )


def _fetch(feed_id: str) -> dict[str, Any]:
    return {"provider": "mobilitydatabase", "feed_id": feed_id}


def _weekday_feed(tmp_path: Path) -> Path:
    """Every 10 minutes from 07:10 on weekdays of 2025, through three stops."""
    trips, times = _line("b", ["S1", "S2", "S3"], [7 * 60 + 10 * k for k in range(10)])
    return _zipped(_feed(trips, times), tmp_path / "f.zip")


# The route reads no deployment here: its caches are off.
_REQUEST: Any = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))


def test_a_timetable_with_days_of_its_own_is_checked_on_them(tmp_path: Path) -> None:
    project = _project(
        [{"fetch": _fetch("mdb-a"), **MARCH}, {"fetch": _fetch("mdb-b"), **JUNE}]
    )
    checked = routes._checked(
        _weekday_feed(tmp_path),
        GtfsFetchSpec(provider="mobilitydatabase", feed_id="mdb-a"),
        project,
        _REQUEST,
    )
    assert (checked.representative_date, checked.date_range) == (
        MARCH["representative_date"],
        tuple(MARCH["date_range"]),
    )


def test_days_of_its_own_the_hours_do_not_measure_fail_the_check(
    tmp_path: Path,
) -> None:
    # A weekday week kept from "Use its own days", then Saturday's hours.
    project = _project(
        [{"fetch": _fetch("mdb-a"), **MARCH}, {"fetch": _fetch("mdb-b")}],
        window="saturday_daytime",
        days=("saturday",),
    )
    with pytest.raises(GtfsDaysInvalid):
        routes._checked(
            _weekday_feed(tmp_path),
            GtfsFetchSpec(provider="mobilitydatabase", feed_id="mdb-a"),
            project,
            _REQUEST,
        )


def test_switching_method_changes_the_download_id_through_interpolation() -> None:
    # legacy_v0 and v1 measure with the same headway model; only v1 interpolates.
    old, new = resolve_methodology("legacy_v0"), resolve_methodology("v1")
    assert old.gtfs_headway_model == new.gtfs_headway_model
    assert old.gtfs_interpolate_stop_times != new.gtfs_interpolate_stop_times
    entries = [{"fetch": _fetch("mdb-a")}]
    assert routes._check_inputs(
        _project(entries, interpolate=bool(old.gtfs_interpolate_stop_times))
    ) != routes._check_inputs(
        _project(entries, interpolate=bool(new.gtfs_interpolate_stop_times))
    )
