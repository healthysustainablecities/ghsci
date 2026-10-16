"""Tier 1 — the days ghsci picks when a project leaves them to it (``_gtfs_days``).

A Monday-start week in which every analysed day runs in every feed at no less
than 0.8 of that weekday's usual trips, nearest the middle of legacy's seasonal
window; each feed its own week when they share none; a single day for a feed
with no full week.
"""

from __future__ import annotations

import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest

from ghsci.bundled_data import (
    LAS_PALMAS_GTFS_ZIP,
    bundled_data_locator,
    resolve_source_locator,
)
from ghsci.loaders.builtins._gtfs_days import (
    FeedDates,
    anchor,
    days_of_entries,
    pick_days,
    service_profile,
)
from ghsci.loaders.builtins.gtfs import GtfsLoader
from ghsci.loaders.taxonomies.gtfs_vocab import WEEKDAYS

pytestmark = pytest.mark.unit

LAS_PALMAS = Path(resolve_source_locator(bundled_data_locator(LAS_PALMAS_GTFS_ZIP)))


def _profile(
    start: date, weeks: int, weekday: int = 100, **overrides: int
) -> dict[date, int]:
    """``weekday`` trips Monday to Friday, 50 on Saturday, 30 on Sunday; an
    override ``d20260504=0`` sets one date."""
    out = {}
    for i in range(weeks * 7):
        day = start + timedelta(days=i)
        out[day] = (weekday, weekday, weekday, weekday, weekday, 50, 30)[day.weekday()]
    for key, n in overrides.items():
        out[date(int(key[1:5]), int(key[5:7]), int(key[7:9]))] = n
    return {d: n for d, n in out.items() if n > 0}


def _week(monday: str, first: str | None = None) -> FeedDates:
    m = date(int(monday[:4]), int(monday[4:6]), int(monday[6:]))
    return FeedDates(
        representative_date=first or monday,
        date_range=(monday, (m + timedelta(days=7)).strftime("%Y%m%d")),
    )


def test_the_anchor_is_the_middle_of_legacys_window() -> None:
    assert anchor(2026, 45.5) == date(2026, 5, 5)  # 5 Apr - 5 Jun
    assert anchor(2026, -37.8) == date(2026, 11, 6)  # 8 Oct - 5 Dec


def test_the_week_of_the_anchor_wins() -> None:
    pick = pick_days([_profile(date(2026, 3, 2), 20)], WEEKDAYS, date(2026, 5, 5))
    assert pick.kind == "week"
    assert pick.shared == _week("20260504")


def test_a_holiday_moves_the_pick_to_the_nearest_full_week() -> None:
    # Holidays on Wednesday 6 May and Wednesday 29 April: the anchor's week and
    # the one before are reduced; 11 May is nearer than 20 April.
    profile = _profile(date(2026, 3, 2), 20, d20260506=20, d20260429=20)
    pick = pick_days([profile], WEEKDAYS, date(2026, 5, 5))
    assert pick.shared == _week("20260511")


def test_a_tie_goes_to_the_earlier_week() -> None:
    # The anchor's own week is cut on Wednesday: 27 Apr and 11 May are equally near.
    profile = _profile(date(2026, 3, 2), 20, d20260506=10)
    pick = pick_days([profile], WEEKDAYS, date(2026, 5, 5))
    assert pick.shared == _week("20260427")


def test_a_saturday_analysis_names_the_saturday() -> None:
    pick = pick_days([_profile(date(2026, 3, 2), 20)], ("saturday",), date(2026, 5, 5))
    assert pick.shared == _week("20260504", first="20260509")


def test_later_weeks_cut_to_a_third_are_not_picked() -> None:
    """Milan's ATM feed, as published on 13 Oct 2026: about 25,000 weekday trips
    to 2 Oct, about 9,000 after. The full weeks are September's."""
    full = _profile(date(2026, 9, 14), 3, weekday=25_000)
    cut = _profile(date(2026, 10, 5), 3, weekday=9_000)
    trenord = _profile(date(2026, 7, 27), 20, weekday=2_900)
    pick = pick_days([full | cut, trenord], WEEKDAYS, date(2026, 5, 5))
    assert pick.shared == _week("20260914")


def test_feeds_sharing_no_week_get_their_own() -> None:
    spring = _profile(date(2026, 3, 2), 8)
    autumn = _profile(date(2026, 9, 7), 8)
    pick = pick_days([spring, autumn], WEEKDAYS, date(2026, 5, 5))
    assert pick.kind == "per_feed"
    assert pick.per_feed == [_week("20260420"), _week("20260907")]


def test_a_feed_with_no_full_week_gets_its_nearest_day_and_one_with_none_nothing() -> (
    None
):
    three_days = {
        date(2026, 5, 12): 100,
        date(2026, 5, 13): 100,
        date(2026, 5, 14): 100,
    }
    weekend_only = {date(2026, 5, 9): 50, date(2026, 5, 10): 30}
    pick = pick_days([three_days, weekend_only], WEEKDAYS, date(2026, 5, 5))
    assert pick.per_feed == [FeedDates(representative_date="20260512"), None]


def _zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def test_the_profile_weighs_each_service_by_its_trips(tmp_path: Path) -> None:
    feed = _zip(
        tmp_path / "f.zip",
        {
            "trips.txt": "route_id,service_id,trip_id\nR,W,1\nR,W,2\nR,W,3\nR,S,4\n",
            "calendar.txt": (
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
                "start_date,end_date\n"
                "W,1,1,1,1,1,0,0,20260504,20260510\n"
                "S,0,0,0,0,0,1,1,20260504,20260510\n"
            ),
            # Friday is a holiday on the Sunday timetable; listed twice, counted once.
            # Removing W on a Saturday, when it does not run, changes nothing.
            "calendar_dates.txt": (
                "service_id,date,exception_type\n"
                "W,20260508,2\nS,20260508,1\nS,20260508,1\nW,20260511,1\nW,20260509,2\n"
            ),
        },
    )
    with zipfile.ZipFile(feed) as zf:
        profile = service_profile(zf)
    assert profile == {
        date(2026, 5, 4): 3,
        date(2026, 5, 5): 3,
        date(2026, 5, 6): 3,
        date(2026, 5, 7): 3,
        date(2026, 5, 8): 1,
        date(2026, 5, 9): 1,
        date(2026, 5, 10): 1,
        date(2026, 5, 11): 3,
    }


def test_a_calendar_spanning_centuries_is_refused_at_once(tmp_path: Path) -> None:
    """Rows from 1900 to 2200, many times over: walking them would hold the server
    for minutes. Refused after a bounded number of days instead."""
    import time

    from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused

    rows = "".join(f"S{i},1,1,1,1,1,1,1,19000101,22001231\n" for i in range(500))
    feed = _zip(
        tmp_path / "f.zip",
        {
            "trips.txt": "route_id,service_id,trip_id\n"
            + "".join(f"R,S{i},{i}\n" for i in range(500)),
            "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,"
            "saturday,sunday,start_date,end_date\n" + rows,
        },
    )
    started = time.monotonic()
    with zipfile.ZipFile(feed) as zf, pytest.raises(GtfsFeedRefused):
        service_profile(zf)
    assert time.monotonic() - started < 30


def test_the_weekly_sums_are_the_day_by_day_walk() -> None:
    """``_weekly_trips`` (one difference array per weekday) gives what walking
    every day of every calendar row gives."""
    import random

    from ghsci.loaders.builtins._gtfs_days import _weekly_trips

    rng = random.Random(7)
    for _ in range(50):
        rows = []
        for _ in range(rng.randint(1, 20)):
            start = date(2020, 1, 1) + timedelta(days=rng.randint(0, 2000))
            end = start + timedelta(days=rng.randint(0, 400))
            rows.append(
                (start, end, [rng.random() < 0.6 for _ in range(7)], rng.randint(1, 50))
            )
        walked: dict[date, int] = {}
        for start, end, flags, n in rows:
            day = start
            while day <= end:
                if flags[day.weekday()]:
                    walked[day] = walked.get(day, 0) + n
                day += timedelta(days=1)
        assert _weekly_trips(rows) == walked


def test_las_palmas_is_measured_in_the_week_of_1_may_2023() -> None:
    with zipfile.ZipFile(LAS_PALMAS) as zf:
        profile = service_profile(zf)
    pick = pick_days([profile], WEEKDAYS, anchor(2023, 28.1))
    assert pick.shared == _week("20230501")


def test_the_loader_picks_the_days_once_the_feeds_are_local() -> None:
    params = {
        "feature_type_id": "ft",
        "feed_paths": [str(LAS_PALMAS)],
        "auto_days_year": 2023,
    }
    resolved = GtfsLoader.resolve_runtime_params(params, {})
    assert resolved["representative_date"] == "20230501"
    assert resolved["date_range"] == ("20230501", "20230508")
    # Days already stated are never re-picked.
    assert GtfsLoader.resolve_runtime_params(resolved, {}) == resolved


def test_the_resolver_shares_equal_days_and_keeps_different_ones() -> None:
    a = {"source_path": "/a.zip", "representative_date": "20240515"}
    b = {"source_path": "/b.zip", "representative_date": "20240603"}
    fetched = {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-1"}}
    assert days_of_entries([a, {**b, "representative_date": "20240515"}], 2026) == {
        "representative_date": "20240515"
    }
    assert days_of_entries([a, b], 2026) == {
        "feed_dates": {
            "/a.zip": {"representative_date": "20240515", "date_range": None},
            "/b.zip": {"representative_date": "20240603", "date_range": None},
        }
    }
    assert days_of_entries([], 2026) == {}
    assert days_of_entries([{"source_path": "/a.zip"}, fetched], 2026) == {
        "auto_days_year": 2026
    }
    assert days_of_entries([a, fetched], 2026) == {
        "feed_dates": {
            "/a.zip": {"representative_date": "20240515", "date_range": None}
        },
        "auto_days_year": 2026,
    }


def _tiny_feed(path: Path, start: str, end: str, stop: str) -> Path:
    """One route, a departure every 10 min 07:00-07:50 on weekdays."""
    trips = "".join(f"R,W,T{i}\n" for i in range(6))
    times = "".join(
        f"T{i},07:{10 * i:02d}:00,07:{10 * i:02d}:00,{stop}1,1\n"
        f"T{i},07:{10 * i + 5:02d}:00,07:{10 * i + 5:02d}:00,{stop}2,2\n"
        for i in range(6)
    )
    return _zip(
        path,
        {
            "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\na,A,https://a.test,UTC\n",
            "routes.txt": "route_id,agency_id,route_short_name,route_type\nR,a,1,3\n",
            "stops.txt": (
                "stop_id,stop_name,stop_lat,stop_lon\n"
                f"{stop}1,A,45.000,12.500\n{stop}2,B,45.001,12.500\n"
            ),
            "trips.txt": "route_id,service_id,trip_id\n" + trips,
            "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            + times,
            "calendar.txt": (
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
                f"start_date,end_date\nW,1,1,1,1,1,0,0,{start},{end}\n"
            ),
        },
    )


def test_feeds_sharing_no_week_are_each_measured_on_their_own(tmp_path: Path) -> None:
    import shapely.geometry as sg

    from ghsci.loaders.builtins.gtfs import GtfsLoaderParams

    spring = _tiny_feed(tmp_path / "spring.zip", "20260302", "20260424", "S")
    autumn = _tiny_feed(tmp_path / "autumn.zip", "20260907", "20261030", "A")
    resolved = GtfsLoader.resolve_runtime_params(
        {
            "feature_type_id": "ft",
            "feed_paths": [str(spring), str(autumn)],
            "auto_days_year": 2026,
            "time_window": {"start": "07:00:00", "end": "08:00:00"},
        },
        {},
    )
    assert resolved["feed_dates"] == {
        str(spring): {
            "representative_date": "20260420",
            "date_range": ("20260420", "20260427"),
        },
        str(autumn): {
            "representative_date": "20260907",
            "date_range": ("20260907", "20260914"),
        },
    }
    records = list(
        GtfsLoader()._load_and_compute(
            GtfsLoaderParams.model_validate(resolved), sg.box(12.4, 44.9, 12.6, 45.1)
        )
    )
    by_stop = {r.raw_stop_id: r for r in records}
    assert set(by_stop) == {"S1", "S2", "A1", "A2"}
    assert by_stop["S1"].representative_date == "20260420"
    assert by_stop["A1"].representative_date == "20260907"
    assert by_stop["S1"].headway_min == pytest.approx(10.0)
    assert by_stop["A1"].service_coverage == pytest.approx(1.0)


def test_a_fetched_feeds_days_follow_it_to_its_downloaded_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ghsci.loaders.builtins import _gtfs_fetch

    local = tmp_path / "mdb-1.zip"
    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", lambda spec, *a, **k: local)
    days = {"representative_date": "20240515", "date_range": None}
    resolved = GtfsLoader.resolve_runtime_params(
        {
            "feature_type_id": "ft",
            "fetch_feeds": [{"provider": "mobilitydatabase", "feed_id": "mdb-1"}],
            "fetch_cache_dir": str(tmp_path),
            "feed_dates": {"fetch:mobilitydatabase:mdb-1": days},
        },
        {},
    )
    assert resolved["feed_paths"] == [str(local)]
    assert resolved["feed_dates"] == {str(local): days}


# --- Review 2026-10-15, items 3, 7 and n ------------------------------------------


def _calendar_zip(
    path: Path, rows: list[tuple[str, int, str, str]], dates: str = ""
) -> Path:
    """A feed whose services run Mon-Fri: (service_id, trips, start, end) each."""
    trips = "".join(f"R,{sid},{sid}{i}\n" for sid, n, _, _ in rows for i in range(n))
    calendar = "".join(
        f"{sid},1,1,1,1,1,0,0,{start},{end}\n" for sid, _, start, end in rows
    )
    return _zip(
        path,
        {
            "trips.txt": "route_id,service_id,trip_id\n" + trips,
            "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,"
            "saturday,sunday,start_date,end_date\n" + calendar,
            **(
                {"calendar_dates.txt": "service_id,date,exception_type\n" + dates}
                if dates
                else {}
            ),
        },
    )


def _pick(path: Path, around: date) -> FeedDates | None:
    with zipfile.ZipFile(path) as zf:
        profile = service_profile(zf, around)
    return pick_days([profile], WEEKDAYS, around).shared


def test_a_far_end_date_does_not_make_a_two_trip_week_usual(tmp_path: Path) -> None:
    """Review 3(a): a 2-trip service running to 2099 (a common placeholder) made
    2 trips the median weekday, so a 2-trip week counted as full."""
    feed = _calendar_zip(
        tmp_path / "a.zip",
        [("W", 100, "20261102", "20270326"), ("E", 2, "20261102", "20991231")],
    )
    assert _pick(feed, anchor(2027, 45.5)) == _week("20270322")


def test_a_holiday_is_reduced_beside_a_long_low_service(tmp_path: Path) -> None:
    """Review 3(b): with the placeholder service present, Wednesday 6 May (21
    trips against 101) still counts as a holiday, and the pick leaves its week."""
    feed = _calendar_zip(
        tmp_path / "b.zip",
        [
            ("W", 100, "20260105", "20261231"),
            ("E", 1, "20260105", "20991231"),
            ("H", 20, "20260101", "20260101"),
        ],
        dates="W,20260506,2\nH,20260506,1\n",
    )
    picked = _pick(feed, anchor(2026, 45.5))
    assert picked is not None and picked.date_range is not None
    assert not picked.date_range[0] <= "20260506" < picked.date_range[1]


def test_a_longer_cut_back_timetable_is_not_the_usual_one(tmp_path: Path) -> None:
    """Review 3(c), Milan-shaped: 25,000 weekday trips for five weeks, then a
    cut-back 9,000 for six months. For a study of 2027 (anchor after the feed)
    the old median made the cut-back usual and picked its last week; the full
    service is the usual one, so its last full week is picked."""
    feed = _calendar_zip(
        tmp_path / "c.zip",
        [("F", 250, "20260914", "20261019"), ("C", 90, "20261020", "20270430")],
    )
    assert _pick(feed, anchor(2027, 45.5)) == _week("20261012")


def test_a_calendar_from_year_1_to_9999_is_profiled_fast(tmp_path: Path) -> None:
    """Review 7: the walk is bounded by the study's horizon, never the row's span."""
    import time

    feed = _calendar_zip(tmp_path / "y.zip", [("W", 3, "00010101", "99991230")])
    started = time.monotonic()
    with zipfile.ZipFile(feed) as zf:
        profile = service_profile(zf, anchor(2026, 45.5))
    assert time.monotonic() - started < 0.5
    assert profile and max(profile) - min(profile) < timedelta(days=5 * 366)


def test_a_tie_goes_to_the_week_whose_days_are_nearer(tmp_path: Path) -> None:
    """Review n: the anchor's own week is reduced; the weeks either side are a
    Monday-to-Monday tie, and the later one's days are nearer a Friday anchor."""
    feed = _calendar_zip(
        tmp_path / "n.zip",
        [("W", 100, "20260406", "20260626"), ("X", 1, "20260406", "20260626")],
        dates="".join(f"W,202605{d:02d},2\n" for d in range(4, 9)),
    )
    assert _pick(feed, date(2026, 5, 8)) == _week("20260511")


def test_a_range_without_its_representative_date_is_refused() -> None:
    """Review item b: a stated date_range was dropped and the days picked instead."""
    from ghsci.loaders.builtins._gtfs_days import days_of_entries
    from ghsci.storage.errors import UnresolvableConfigError

    with pytest.raises(UnresolvableConfigError) as raised:
        days_of_entries(
            [{"source_path": "a.zip", "date_range": ["20260914", "20260921"]}], 2026
        )
    assert raised.value.context["error_code"] == "gtfs_service_day_invalid"


def test_two_copies_of_one_feed_keep_their_own_days() -> None:
    """Review item j: the copy (dataset_id) is part of a fetched feed's key, so two
    pinned copies of one feed do not share, or swap, their days."""
    from ghsci.loaders.builtins._gtfs_days import days_of_entries

    entries = [
        {
            "fetch": {
                "provider": "mobilitydatabase",
                "feed_id": "mdb-1",
                "dataset_id": f"mdb-1-{stamp}",
            },
            "representative_date": day,
        }
        for stamp, day in (("202301010000", "20230503"), ("202401010000", "20240508"))
    ]
    own = days_of_entries(entries, 2024)["feed_dates"]
    assert sorted(d["representative_date"] for d in own.values()) == [
        "20230503",
        "20240508",
    ]
