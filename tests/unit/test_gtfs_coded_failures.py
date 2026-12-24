"""Tier 1 — a GTFS headway run ends in stop records or a coded error, never in an
uncoded one.

The area cut (``_gtfs_slim``) keeps every trip and only the stop times of the trips
that call in the study area. On an analysed date on which only trips outside the
area run, gtfs-kit joined that day's trips to no stop time and raised (``At least one
trip direction ID value must be non-NaN`` split by direction, ``KeyError:
'start_time'`` pooled), and the loader passed it on as a plain ``ValueError``: the
run's failure screen could not say what to change. A day with no service in the area
is no stop, and an empty layer is ``GtfsNoStopsInArea``.
"""

from __future__ import annotations

import tempfile
import zipfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import shapely.geometry as sg
from hypothesis import event, given
from hypothesis import strategies as st

from ghsci.loaders.builtins import _gtfs_slim
from ghsci.loaders.builtins._gtfs_calendar import weekday_column
from ghsci.loaders.builtins.gtfs import (
    GtfsLoader,
    GtfsLoaderParams,
    _StopRecord,
)
from ghsci.loaders.taxonomies.gtfs_vocab import (
    DAYS_OF_WEEK,
    TimeOfDayWindow,
    resolve_service_days,
)

pytestmark = pytest.mark.unit

FEATURE_TYPE_ID = "00000000-0000-4000-8000-000000000001"
AREA = sg.box(12.4, 44.9, 12.6, 45.1)
CALENDAR_HEADER = (
    "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
    "start_date,end_date\n"
)


def _zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def _two_lines(path: Path, *, calendar: str) -> Path:
    """Line X calls at S1 and S2 inside the area, line Y at F1 and F2 far outside it;
    six trips each, ten minutes apart from 07:00, every trip in direction 0."""
    trips = "".join(f"RX,X,X{i},0\nRY,Y,Y{i},0\n" for i in range(6))
    stop_times = "".join(
        f"{line}{i},07:{10 * i:02d}:00,07:{10 * i:02d}:00,{a},1\n"
        f"{line}{i},07:{10 * i + 5:02d}:00,07:{10 * i + 5:02d}:00,{b},2\n"
        for i in range(6)
        for line, a, b in (("X", "S1", "S2"), ("Y", "F1", "F2"))
    )
    return _zip(
        path,
        {
            "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n"
            "a,A,https://a.test,UTC\n",
            "routes.txt": "route_id,agency_id,route_short_name,route_type\n"
            "RX,a,X,3\nRY,a,Y,3\n",
            "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n"
            "S1,A,45.000,12.500\nS2,B,45.001,12.500\n"
            "F1,C,40.000,10.000\nF2,D,40.001,10.000\n",
            "trips.txt": "route_id,service_id,trip_id,direction_id\n" + trips,
            "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,"
            "stop_sequence\n" + stop_times,
            "calendar.txt": CALENDAR_HEADER + calendar,
        },
    )


# Line X ends on Wednesday 6 May 2026; line Y runs on every weekday to October.
X_ENDS_MIDWEEK = (
    "X,1,1,1,1,1,0,0,20260302,20260506\nY,1,1,1,1,1,0,0,20260302,20261030\n"
)
MODELS = [
    {},
    {"legacy_no_direction_split": True},
    {"headway_model": "legacy"},
    {"headway_model": "legacy_corrected"},
]


def _records(
    monkeypatch: pytest.MonkeyPatch, path: Path, *, cut: bool = True, **params: Any
) -> list[dict[str, Any]]:
    """The loader's records, from the area cut or (``cut=False``) the whole feed."""
    if not cut:
        real = _gtfs_slim.area_slim_zip

        def whole(src: Path, polygon: Any, dest: Path) -> tuple[Path, frozenset[str]]:
            return src, real(src, polygon, dest)[1]

        monkeypatch.setattr(_gtfs_slim, "area_slim_zip", whole)
    try:
        loader_params = GtfsLoaderParams(
            feature_type_id=FEATURE_TYPE_ID, feed_paths=[str(path)], **params
        )
        records = list(GtfsLoader()._load_and_compute(loader_params, AREA))
    finally:
        monkeypatch.undo()
    return [{**vars(r), "geometry": r.geometry.wkb} for r in records]


@pytest.mark.parametrize("model", MODELS)
def test_a_date_served_only_outside_the_area_gives_no_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: dict[str, Any]
) -> None:
    """Thursday 7 May: only line Y runs, and it never enters the area."""
    feed = _two_lines(tmp_path / "feed.zip", calendar=X_ENDS_MIDWEEK)
    assert _records(monkeypatch, feed, representative_date="20260507", **model) == []


@pytest.mark.parametrize("model", MODELS)
def test_a_week_past_the_end_of_the_line_in_the_area_counts_the_days_it_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: dict[str, Any]
) -> None:
    """The week of 4 May: line X runs Monday to Wednesday. Its stops are measured on
    those days, exactly as from the whole feed, and S1 is served three days in five
    (S2 is the last stop, where ``legacy_corrected`` counts no departure)."""
    feed = _two_lines(tmp_path / "feed.zip", calendar=X_ENDS_MIDWEEK)
    days = {"representative_date": "20260504", "date_range": ("20260504", "20260511")}
    records = _records(monkeypatch, feed, **days, **model)
    assert records == _records(monkeypatch, feed, cut=False, **days, **model)
    by_stop = {r["raw_stop_id"]: r for r in records}
    assert sorted(by_stop) == ["S1", "S2"]
    assert by_stop["S1"]["service_coverage"] == 0.6
    assert {r["num_trips"] for r in records} == {6}


def test_a_feed_gtfs_kit_cannot_compute_fails_with_a_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import gtfs_kit as gk

    def fails(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("not a timetable gtfs-kit can read")

    monkeypatch.setattr(gk.Feed, "compute_stop_stats", fails)
    feed = _two_lines(tmp_path / "feed.zip", calendar=X_ENDS_MIDWEEK)
    params = GtfsLoaderParams(
        feature_type_id=FEATURE_TYPE_ID,
        feed_paths=[str(feed)],
        representative_date="20260504",
    )
    with pytest.raises(ValueError) as excinfo:
        list(GtfsLoader()._load_and_compute(params, AREA))
    assert getattr(excinfo.value, "error_code", None) == "gtfs_feed_unreadable"


# ---------------------------------------------------------------------
# Random small feeds.
# ---------------------------------------------------------------------

MONDAY = date(2026, 4, 27)
FEED_DAYS = 28  # the feeds' calendars fall in the four weeks from MONDAY
WEEK_PATTERNS = [[1, 1, 1, 1, 1, 0, 0], [1] * 7, [0, 0, 0, 0, 0, 1, 1]]
WINDOWS: list[Any] = [
    "weekday_am_peak",
    "saturday_daytime",
    TimeOfDayWindow(start="06:00:00", end="12:00:00"),
]


def _day(offset: int) -> str:
    return (MONDAY + timedelta(days=offset)).strftime("%Y%m%d")


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}:00"


@st.composite
def _cases(draw: st.DrawFn) -> tuple[dict[str, str], dict[str, Any]]:
    """A feed of a few stops inside and outside ``AREA``, a few routes and trips
    (``direction_id`` set, blank or no column), calendars with random weekdays,
    spans and exceptions; and days, hours and a headway model to measure it with."""
    # One or two stops inside the area, one or two far outside it.
    lines = {
        "in": [f"S{i}" for i in range(draw(st.integers(1, 2)))],
        "out": [f"F{i}" for i in range(draw(st.integers(1, 2)))],
    }
    lines["across"] = lines["in"] + lines["out"]
    stops = "".join(
        f"{s},{s},{(45.0 if s[0] == 'S' else 40.0) + int(s[1:]) / 1000},"
        f"{12.5 if s[0] == 'S' else 10.0}\n"
        for s in lines["across"]
    )
    # A service runs on weekdays, every day, at weekends or on random days, over the
    # four weeks less up to two at each end.
    services = draw(
        st.lists(
            st.tuples(
                st.sampled_from(WEEK_PATTERNS)
                | st.lists(st.sampled_from([1, 0]), min_size=7, max_size=7),
                st.integers(0, 13),
                st.integers(0, 13),
            ),
            min_size=2,
            max_size=3,
        )
    )
    calendar = "".join(
        f"W{i},{','.join(map(str, flags))},{_day(start)},{_day(FEED_DAYS - 1 - cut)}\n"
        for i, (flags, start, cut) in enumerate(services)
    )
    exceptions = draw(
        st.lists(
            st.tuples(
                st.integers(0, len(services) - 1),
                st.integers(0, FEED_DAYS - 1),
                st.sampled_from([1, 2]),
            ),
            max_size=3,
            unique_by=lambda e: (e[0], e[1]),
        )
    )
    # A route runs one line, inside the area, outside it or across, on one service, as
    # a real feed's lines keep their own timetables: a day on which only the lines
    # outside run is the area cut's hard case. The simplest draw gives each route a
    # line and a service of its own.
    sides = ["in", "out", "across"]
    routes = [
        (
            draw(st.sampled_from([3, 0, 700])),
            sides[(i + draw(st.integers(0, len(sides) - 1))) % len(sides)],
            (i + draw(st.integers(0, len(services) - 1))) % len(services),
        )
        for i in range(draw(st.integers(2, 3)))
    ]
    # Every trip's direction_id set (the split), some blank, or no column at all.
    directions = draw(st.sampled_from([["0", "1"], ["0", "1", ""], None]))
    # A trip calls at up to three stops of its route's line, now and then at none (a
    # trip with no stop times). The simplest draw takes the routes in turn.
    trips = []
    for i in range(draw(st.integers(2, 6))):
        route = (i + draw(st.integers(0, len(routes) - 1))) % len(routes)
        line = draw(st.permutations(lines[routes[route][1]]))
        trips.append(
            (
                route,
                draw(st.sampled_from(directions or [""])),
                line[: draw(st.sampled_from([2, 3, 1, 0]))],
                draw(st.integers(6 * 60 + 30, 11 * 60)),
                draw(st.integers(1, 15)),
            )
        )
    files = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n"
        "a,A,https://a.test,UTC\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_type\n"
        + "".join(f"R{i},a,{i},{kind}\n" for i, (kind, _, _) in enumerate(routes)),
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n" + stops,
        "trips.txt": (
            "route_id,service_id,trip_id,direction_id\n"
            if directions
            else "route_id,service_id,trip_id\n"
        )
        + "".join(
            f"R{r},W{routes[r][2]},T{i}" + (f",{d}\n" if directions else "\n")
            for i, (r, d, _, _, _) in enumerate(trips)
        ),
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        + "".join(
            f"T{i},{_clock(first + k * gap)},{_clock(first + k * gap)},{stop},{k + 1}\n"
            for i, (_, _, calls, first, gap) in enumerate(trips)
            for k, stop in enumerate(calls)
        ),
        "calendar.txt": CALENDAR_HEADER + calendar,
    }
    if exceptions:
        files["calendar_dates.txt"] = "service_id,date,exception_type\n" + "".join(
            f"W{s},{_day(d)},{t}\n" for s, d, t in exceptions
        )

    window = draw(st.sampled_from(WINDOWS))
    service_days = draw(st.sampled_from([None, DAYS_OF_WEEK]))
    measured = resolve_service_days(window, service_days)
    # Any measured day, before or after the calendars too, as a stated week can; or,
    # in about half the draws, one on which some service runs.
    offsets = [
        o
        for o in range(-3, FEED_DAYS + 3)
        if weekday_column(MONDAY + timedelta(days=o)) in measured
    ]
    served = [
        o
        for o in offsets
        if any(
            start <= o <= FEED_DAYS - 1 - cut and flags[o % 7]
            for flags, start, cut in services
        )
    ]
    first = draw(st.sampled_from(served if served and draw(st.booleans()) else offsets))
    params: dict[str, Any] = {
        # gtfs_kit, the default, in half the draws.
        "headway_model": draw(
            st.sampled_from(["gtfs_kit", "legacy", "gtfs_kit", "legacy_corrected"])
        ),
        "legacy_no_direction_split": draw(st.booleans()),
        "time_window": window,
        "service_days": service_days,
        "representative_date": _day(first),
    }
    if draw(st.sampled_from([True, False])):
        before, after = draw(st.integers(0, 7)), draw(st.integers(1, 14))
        params["date_range"] = (_day(first - before), _day(first + after))
    return files, params


@given(case=_cases())
def test_a_random_small_feed_gives_records_or_a_coded_error(
    case: tuple[dict[str, str], dict[str, Any]],
) -> None:
    """The profile's 100 examples take about 15 s; ``HYPOTHESIS_PROFILE=explore``
    draws 2,000."""
    files, params = case
    with tempfile.TemporaryDirectory() as tmp:
        feed = _zip(Path(tmp) / "feed.zip", files)
        loader_params = GtfsLoaderParams(
            feature_type_id=FEATURE_TYPE_ID, feed_paths=[str(feed)], **params
        )
        try:
            records = list(GtfsLoader()._load_and_compute(loader_params, AREA))
        except Exception as exc:
            code = getattr(exc, "error_code", None)
            if not isinstance(code, str):
                raise
            event(f"error {code}")
            return
    event("stops" if records else "no stop")
    assert all(isinstance(r, _StopRecord) for r in records)


def _without(files: dict[str, str], member: str, column: str | None) -> dict[str, str]:
    """``files`` with ``member`` emptied (``column`` None), or without ``column``."""
    rows = [line.split(",") for line in files[member].strip().split("\n")]
    at = None if column is None else rows[0].index(column)
    kept = [[cell for i, cell in enumerate(row) if i != at] for row in rows]
    text = "" if column is None else "\n".join(",".join(row) for row in kept) + "\n"
    return {**files, member: text}


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(
    ("member", "column"),
    [
        ("routes.txt", None),
        ("routes.txt", "route_id"),
        ("trips.txt", None),
        ("trips.txt", "route_id"),
        ("trips.txt", "service_id"),
        ("trips.txt", "trip_id"),
        ("calendar.txt", "service_id"),
        ("calendar.txt", "start_date"),
        ("calendar.txt", "end_date"),
        ("calendar_dates.txt", "date"),
        ("frequencies.txt", "headway_secs"),
    ],
)
def test_a_feed_without_a_file_or_column_the_loader_reads_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    model: dict[str, Any],
    member: str,
    column: str | None,
) -> None:
    """gtfs-kit reads a feed without routes.txt, or a trips.txt without
    ``service_id``; the loader then failed on ``None`` or a ``KeyError``, with no
    code for the failure screen."""
    whole = _two_lines(tmp_path / "whole.zip", calendar=X_ENDS_MIDWEEK)
    with zipfile.ZipFile(whole) as zf:
        files = {name: zf.read(name).decode() for name in zf.namelist()}
    files["calendar_dates.txt"] = "service_id,date,exception_type\nX,20260504,1\n"
    files["frequencies.txt"] = (
        "trip_id,start_time,end_time,headway_secs\nX0,07:00:00,08:00:00,600\n"
    )
    feed = _zip(tmp_path / "feed.zip", _without(files, member, column))
    with pytest.raises(ValueError, match="cannot be read as GTFS") as failure:
        _records(monkeypatch, feed, representative_date="20260504", **model)
    assert getattr(failure.value, "error_code", None) == "gtfs_feed_unreadable"


@pytest.mark.parametrize("agency", [None, "agency_id,agency_name\n"])
def test_a_route_filter_on_a_feed_without_agencies_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agency: str | None
) -> None:
    """gtfs-kit's route restriction reads agency.txt: without one it raised
    ``TypeError: object of type 'NoneType' has no len()``."""
    whole = _two_lines(tmp_path / "whole.zip", calendar=X_ENDS_MIDWEEK)
    with zipfile.ZipFile(whole) as zf:
        files = {name: zf.read(name).decode() for name in zf.namelist()}
    del files["agency.txt"]
    if agency is not None:
        files["agency.txt"] = agency
    feed = _zip(tmp_path / "feed.zip", files)
    with pytest.raises(ValueError, match="agency.txt is missing or empty") as failure:
        _records(monkeypatch, feed, representative_date="20260504", route_types=[3])
    assert getattr(failure.value, "error_code", None) == "gtfs_feed_unreadable"
    # no filter: gtfs-kit's own model never reads it, and the stops are measured
    assert _records(monkeypatch, feed, representative_date="20260504")


def test_a_route_filter_on_routes_without_a_type_is_unreadable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``KeyError: 'route_type'`` under a filter (every legacy model has one);
    without a filter the column is not read."""
    whole = _two_lines(tmp_path / "whole.zip", calendar=X_ENDS_MIDWEEK)
    with zipfile.ZipFile(whole) as zf:
        files = {name: zf.read(name).decode() for name in zf.namelist()}
    feed = _zip(tmp_path / "feed.zip", _without(files, "routes.txt", "route_type"))
    with pytest.raises(ValueError, match="routes.txt has no route_type") as failure:
        _records(
            monkeypatch, feed, representative_date="20260504", headway_model="legacy"
        )
    assert getattr(failure.value, "error_code", None) == "gtfs_feed_unreadable"
    assert _records(monkeypatch, feed, representative_date="20260504")
