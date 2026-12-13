"""Tier 1 — a timetable that is not quite GTFS gets a result or a coded error, never
an uncoded one, and no settings route answers it with a 500 (plan GTFS-6).

- A calendar dated in year 1 or 9999 overflowed the day pick's date arithmetic
  (``OverflowError``: a 500 from ``/days``, an uncoded failure of the run), and a
  calendar row with a field missing broke the quick check (``AttributeError``, a
  500). Calendars are read within 1900-2199, and what a route cannot read is coded.
  The fuzzing found three more uncoded failures of the run: a blank calendar date
  (``TypeError`` in the feed's span), a field gtfs-kit cannot type, and a time with
  a twenty-digit hour (``OverflowError`` from ``pd.to_timedelta``, told to coerce),
  and one of legacy's: a ``frequencies.txt`` time that is not one.
- A three-digit hour with a leading zero (``010:00:00``) was kept as written. Legacy's
  counter compares times as text, so a window of ``010:00:00``-``019:00:00``, or a
  feed's ``007:10:00``, counted no departure and the stops had no headway. Hours are
  kept with no leading zero beyond two digits, in the window and in the stop times.
- A zip of feeds beside one of its own inner feeds measured that feed twice (the
  apply refused the duplicate stop ids), and one catalogue feed added twice with
  different days kept the last entry's days without a word.
- The extended route types 300, 500 and 600 had no base mode, and 405 (monorail)
  read as metro.
"""

from __future__ import annotations

import csv
import functools
import io
import tempfile
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
import shapely.geometry as sg
from hypothesis import event, given
from hypothesis import strategies as st
from pydantic import ValidationError

from ghsci.loaders import _download
from ghsci.loaders.builtins._gtfs_days import (
    RouteFilter,
    anchor,
    days_of_entries,
    feed_profile,
    pick_days,
)
from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused
from ghsci.loaders.builtins.gtfs import (
    GtfsFeedUnreadable,
    GtfsLoader,
    GtfsLoaderParams,
    GtfsNoStopsInArea,
    GtfsSameFeedTwice,
    _StopRecord,
)
from ghsci.loaders.taxonomies.gtfs_vocab import (
    DAYS_OF_WEEK,
    WEEKDAYS,
    TimeOfDayWindow,
    base_route_type,
)
from ghsci.storage.errors import UnresolvableConfigError
from tests.unit.test_gtfs_loader import _make_ctx, _make_region_upstream

pytestmark = pytest.mark.unit

FEATURE_TYPE_ID = "00000000-0000-4000-8000-000000000001"
AREA = sg.box(12.4, 44.9, 12.6, 45.1)
CALENDAR_HEADER = ["service_id", *DAYS_OF_WEEK, "start_date", "end_date"]
WEEKDAY_SERVICE = ["W", "1", "1", "1", "1", "1", "0", "0", "20260101", "20261231"]
MONDAY = "20260504"
WEEK = (MONDAY, "20260511")


def _table(header: list[str], rows: list[list[str]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


def _zip(path: Path, files: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def _files(
    departures: list[str],
    *,
    stops: tuple[str, str] = ("S1", "S2"),
    calendar: list[list[str]] | None = None,
    calendar_dates: list[list[str]] | None = None,
    frequencies: list[list[str]] | None = None,
) -> dict[str, str | bytes]:
    """A line through two stops inside ``AREA``, one trip per departure (the second
    stop at the same time), on weekdays of 2026 unless ``calendar`` says otherwise;
    ``frequencies`` rows are ``trip_id, start_time, end_time, headway_secs``."""
    a, b = stops
    files: dict[str, str | bytes] = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\n"
        "a,A,https://a.test,UTC\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_type\nR,a,1,3\n",
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n"
        f"{a},{a},45.000,12.500\n{b},{b},45.001,12.500\n",
        "trips.txt": "route_id,service_id,trip_id,direction_id\n"
        + "".join(f"R,W,T{i},0\n" for i in range(len(departures))),
        "stop_times.txt": _table(
            ["trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"],
            [
                [f"T{i}", t, t, stop, str(k + 1)]
                for i, t in enumerate(departures)
                for k, stop in enumerate(stops)
            ],
        ),
        "calendar.txt": _table(
            CALENDAR_HEADER, [WEEKDAY_SERVICE] if calendar is None else calendar
        ),
    }
    if calendar_dates is not None:
        files["calendar_dates.txt"] = _table(
            ["service_id", "date", "exception_type"], calendar_dates
        )
    if frequencies is not None:
        files["frequencies.txt"] = _table(
            ["trip_id", "start_time", "end_time", "headway_secs"], frequencies
        )
    return files


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}:00"


EVERY_10 = [_clock(10 * 60 + 10 * i) for i in range(12)]  # 10:00 to 11:50


def _records(path: Path, **params: Any) -> list[dict[str, Any]]:
    """The loader's records for the feed at ``path``, without the feed's own id (the
    hash of the zip's bytes), sorted by stop."""
    loader_params = GtfsLoaderParams(
        feature_type_id=FEATURE_TYPE_ID,
        feed_paths=[str(path)],
        **{"representative_date": MONDAY, "date_range": WEEK, **params},
    )
    records = GtfsLoader()._load_and_compute(loader_params, AREA)
    return sorted(
        (
            {
                **{
                    k: v for k, v in vars(r).items() if k not in ("feed_id", "geometry")
                },
                "namespaced_stop_id": r.raw_stop_id,
                "geometry": r.geometry.wkb,
            }
            for r in records
        ),
        key=lambda r: r["raw_stop_id"],
    )


def _code(exc: BaseException) -> str | None:
    """The code the run's failure screen reads (``diagnostics``): the exception's
    own ``error_code``, or the one in its ``context``."""
    carried = getattr(exc, "context", None)
    if isinstance(carried, dict) and isinstance(carried.get("error_code"), str):
        return str(carried["error_code"])
    own = getattr(exc, "error_code", None)
    return own if isinstance(own, str) else None


# ---------------------------------------------------------------------
# The settings routes, on a bare app with the GTFS router only.
# ---------------------------------------------------------------------


class _Gate:
    async def run(self, fn: Callable[[], Any], *, label: str) -> Any:
        return fn()


def _client(mp: pytest.MonkeyPatch, feeds: list[Path]) -> Any:
    """A client of the GTFS routes for a draft whose timetables are ``feeds``
    (uploads), with the study area ``AREA`` and the app's own error handlers; a
    catalogue feed's check reads the first of them with range requests."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from ghsci.api import errors
    from ghsci.api.routes import gtfs as routes
    from ghsci.loaders.builtins import _gtfs_check

    async def area_of(draft: Any, request: Any) -> Any:
        return AREA

    blob = feeds[0].read_bytes()

    def ranges(request: httpx.Request) -> httpx.Response:
        start, end = (
            int(x) for x in request.headers["range"].removeprefix("bytes=").split("-")
        )
        end = min(end, len(blob) - 1)
        return httpx.Response(
            206,
            content=blob[start : end + 1],
            headers={"Content-Range": f"bytes {start}-{end}/{len(blob)}"},
        )

    mp.setattr(routes, "_area_of", area_of)
    mp.setattr(routes, "_count_check", lambda request: None)
    mp.setattr(_download, "_resolve", lambda host: ["93.184.216.34"])
    mp.setattr(
        routes._gtfs_fetch,
        "download_url_for",
        lambda spec, **kwargs: "https://feeds.example/f.zip",
    )
    mp.setattr(
        routes,
        "quick_check",
        functools.partial(
            _gtfs_check.quick_check, transport=httpx.MockTransport(ranges)
        ),
    )
    app = FastAPI()
    app.include_router(routes.project_router)
    app.add_exception_handler(errors.ProblemError, errors.problem_error_handler)
    app.add_exception_handler(Exception, errors.unhandled_exception_handler)
    draft = {
        "target_year": 2026,
        "sources": {"gtfs": [{"params": {"source_path": str(p)}} for p in feeds]},
    }
    app.state.control_plane = SimpleNamespace(
        project_config=SimpleNamespace(get_draft=lambda project_id: draft)
    )
    app.state.db_gate = _Gate()
    return TestClient(app, raise_server_exceptions=False)


def _days(client: Any) -> httpx.Response:
    response: httpx.Response = client.get(f"/api/v1/projects/{uuid4()}/gtfs/days")
    return response


def _quick_check(client: Any) -> httpx.Response:
    response: httpx.Response = client.get(
        f"/api/v1/projects/{uuid4()}/gtfs/feeds/mobilitydatabase/f1"
    )
    return response


def _answered(response: httpx.Response) -> None:
    """An answer, or a problem with a code the page can name; never a 500."""
    assert response.status_code != 500, response.text
    if response.status_code >= 400:
        assert response.json()["code"], response.text


# ---------------------------------------------------------------------
# Calendars.
# ---------------------------------------------------------------------

OUT_OF_RANGE = {
    "a calendar in year 1": dict(
        calendar=[["W", *"1111111", "00010101", "00010131"]],
    ),
    "a calendar in 9999": dict(
        calendar=[["W", *"1111111", "99991201", "99991231"]],
    ),
    "calendar dates in year 1": dict(
        calendar=[], calendar_dates=[["W", "00010101", "1"]]
    ),
    "calendar dates in 9999": dict(
        calendar=[], calendar_dates=[["W", "99991231", "1"]]
    ),
}


@pytest.mark.parametrize("calendars", OUT_OF_RANGE.values(), ids=OUT_OF_RANGE.keys())
def test_a_calendar_outside_1900_2199_has_no_day_to_pick(
    tmp_path: Path, calendars: dict[str, Any]
) -> None:
    feed = _zip(tmp_path / "f.zip", _files(EVERY_10, **calendars))
    around = anchor(2026, 45.0)
    profile = feed_profile(feed, around)
    assert profile == {}
    assert pick_days([profile], WEEKDAYS, around).per_feed == [None]


def test_a_calendar_row_from_year_1_runs_on_the_days_read(tmp_path: Path) -> None:
    """Cut to 1900-2199, not dropped: a row from year 1 to 2030 runs in 2026."""
    feed = _zip(
        tmp_path / "f.zip",
        _files(EVERY_10, calendar=[["W", *"1111100", "00010101", "20301231"]]),
    )
    around = anchor(2026, 45.0)
    pick = pick_days([feed_profile(feed, around)], WEEKDAYS, around)
    assert pick.shared is not None and pick.shared.date_range == WEEK


@pytest.mark.parametrize("calendars", OUT_OF_RANGE.values(), ids=OUT_OF_RANGE.keys())
def test_the_days_route_answers_a_calendar_outside_1900_2199(
    tmp_path: Path, calendars: dict[str, Any]
) -> None:
    feed = _zip(tmp_path / "f.zip", _files(EVERY_10, **calendars))
    with pytest.MonkeyPatch.context() as mp:
        response = _days(_client(mp, [feed]))
    assert response.status_code == 200, response.text
    assert response.json()["pick"]["per_feed"] == [None]


def test_the_quick_check_reads_a_calendar_row_with_a_field_missing(
    tmp_path: Path,
) -> None:
    """``csv.DictReader`` gives a missing field as None, which ``.strip()`` failed on
    (an uncoded ``AttributeError``, a 500): the row's other date still counts."""
    feed = _zip(
        tmp_path / "f.zip",
        _files(
            EVERY_10,
            calendar=[WEEKDAY_SERVICE, ["X", *"1111100", "20250101"]],
            calendar_dates=[["W", "20270101", "1"], ["W"]],
        ),
    )
    with pytest.MonkeyPatch.context() as mp:
        response = _quick_check(_client(mp, [feed]))
    assert response.status_code == 200, response.text
    assert response.json()["service"] == {"start": "20250101", "end": "20270101"}


def test_the_run_reads_a_calendar_in_year_1_as_no_service(tmp_path: Path) -> None:
    """The run's own day pick: no day to pick, so the layer is empty, by name."""
    feed = _zip(
        tmp_path / "f.zip", _files(EVERY_10, **OUT_OF_RANGE["a calendar in year 1"])
    )
    params = {
        "feature_type_id": FEATURE_TYPE_ID,
        "feed_paths": [str(feed)],
        "auto_days_year": 2026,
    }
    upstreams = {"region": _make_region_upstream(AREA)}
    picked = GtfsLoader.resolve_runtime_params(params, upstreams)
    assert "representative_date" not in picked and not picked.get("feed_dates")
    with pytest.raises(GtfsNoStopsInArea):
        GtfsLoader().derive(_make_ctx(params=picked, tmp_path=tmp_path), upstreams)


def test_a_calendar_date_left_blank_declares_no_span(tmp_path: Path) -> None:
    """gtfs-kit reads a blank date as missing, and the feed's span compared it with
    the others (an uncoded ``TypeError``). The legacy counters read the calendars
    themselves, and an exception of a service with no trips changes nothing; gtfs-kit's
    own calendar lookup cannot read it, which the run names."""
    blank = _zip(tmp_path / "f.zip", _files(EVERY_10, calendar_dates=[["X", "", "1"]]))
    plain = _zip(tmp_path / "p.zip", _files(EVERY_10))
    for model in ("legacy", "legacy_corrected"):
        assert _records(blank, headway_model=model) == _records(
            plain, headway_model=model
        )
    with pytest.raises(GtfsFeedUnreadable):
        _records(blank)


def test_a_weekday_flag_gtfs_kit_cannot_type_is_refused_with_a_code(
    tmp_path: Path,
) -> None:
    feed = _zip(
        tmp_path / "f.zip",
        _files(EVERY_10, calendar=[["W", "x", *"111100", "20260101", "20261231"]]),
    )
    with pytest.raises(GtfsFeedUnreadable):
        _records(feed)


# A calendar date as feeds write it, as they should not, and as no one would.
DATE = st.one_of(
    st.sampled_from(
        [
            "20260504",
            "20260101",
            "20261231",
            "00010101",
            "99991231",
            "00000000",
            "20261301",
            "20260230",
            "19000101",
            "21991231",
            "22000101",
            "",
            " 20260504",
            "2026-05-04",
        ]
    ),
    st.from_regex(r"[0-9]{8}", fullmatch=True),
    st.text(max_size=10),
)
FLAG = st.one_of(st.sampled_from(["1", "0", "", " 1", "2"]), st.text(max_size=3))
EXCEPTION = st.one_of(st.sampled_from(["1", "2", "", "3"]), st.text(max_size=3))


@st.composite
def _calendars(draw: st.DrawFn) -> dict[str, Any]:
    """``calendar.txt`` and ``calendar_dates.txt`` rows of random dates; in a third
    of the draws random flags and exception types too (which gtfs-kit, typing them
    as integers, refuses), and now and then a field short; with the weekday service
    of 2026 in half the draws."""

    def short(row: list[str]) -> list[str]:
        return row[: draw(st.integers(1, len(row) - 1))] if draw(st.booleans()) else row

    messy = draw(st.sampled_from([False, False, True]))
    ragged = draw(st.sampled_from([False, False, True]))
    service = st.sampled_from(["W", "S"])
    rows = draw(
        st.lists(
            st.builds(
                lambda s, flags, a, b: [s, *flags, a, b],
                service,
                st.lists(
                    FLAG if messy else st.sampled_from(["1", "0"]),
                    min_size=7,
                    max_size=7,
                ),
                DATE,
                DATE,
            ),
            max_size=3,
        )
    )
    exceptions = draw(
        st.lists(
            st.builds(
                lambda s, d, e: [s, d, e],
                service,
                DATE,
                EXCEPTION if messy else st.sampled_from(["1", "2"]),
            ),
            max_size=3,
        )
    )
    if draw(st.booleans()):
        rows.append(WEEKDAY_SERVICE)
    if ragged:
        rows, exceptions = [short(r) for r in rows], [short(r) for r in exceptions]
    return {
        "calendar": rows,
        **({"calendar_dates": exceptions} if exceptions else {}),
    }


MODELS = [
    {},
    {"headway_model": "legacy"},
    {"headway_model": "legacy_corrected"},
    {"coverage_model": "reported_service"},
    {"legacy_no_direction_split": True},
]


@given(calendars=_calendars(), model=st.sampled_from(MODELS), auto=st.booleans())
@pytest.mark.pipeline
def test_a_random_calendar_is_measured_or_refused_with_a_code(
    calendars: dict[str, Any], model: dict[str, Any], auto: bool
) -> None:
    """The run, from its day pick (``auto_days_year``) or a stated week, to the stop
    records."""
    with tempfile.TemporaryDirectory() as tmp:
        feed = _zip(Path(tmp) / "f.zip", _files(EVERY_10, **calendars))
        params: dict[str, Any] = {
            "feature_type_id": FEATURE_TYPE_ID,
            "feed_paths": [str(feed)],
            **model,
            **(
                {"auto_days_year": 2026}
                if auto
                else {"representative_date": MONDAY, "date_range": WEEK}
            ),
        }
        try:
            if auto:
                params = GtfsLoader.resolve_runtime_params(
                    params, {"region": _make_region_upstream(AREA)}
                )
            loader_params = GtfsLoaderParams.model_validate(params)
            records = list(GtfsLoader()._load_and_compute(loader_params, AREA))
        except Exception as exc:
            if _code(exc) is None:
                raise
            event(f"error {_code(exc)}")
            return
    event("stops" if records else "no stop")
    assert all(isinstance(r, _StopRecord) for r in records)


@given(calendars=_calendars())
def test_a_random_calendar_gets_an_answer_from_the_settings_routes(
    calendars: dict[str, Any],
) -> None:
    """The days and the catalogue check, each through the app's error handlers."""
    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as mp:
        client = _client(mp, [_zip(Path(tmp) / "f.zip", _files(EVERY_10, **calendars))])
        days, check = _days(client), _quick_check(client)
    _answered(days)
    _answered(check)
    event(f"days {days.status_code}, check {check.status_code}")


# ---------------------------------------------------------------------
# Time strings.
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("written", "stored"),
    [
        ("010:00:00", "10:00:00"),
        ("0025:30:00", "25:30:00"),
        ("000:30:00", "00:30:00"),
        ("7:00:00", "07:00:00"),
        ("07:00:00", "07:00:00"),
        ("25:30:00", "25:30:00"),
        ("100:00:00", "100:00:00"),
    ],
)
def test_the_window_keeps_no_leading_zero_beyond_two_digits(
    written: str, stored: str
) -> None:
    window = TimeOfDayWindow(start=written, end="200:00:00")
    assert window.start == stored


def test_legacy_counts_a_window_written_with_three_digit_hours(tmp_path: Path) -> None:
    feed = _zip(tmp_path / "f.zip", _files(EVERY_10))
    written = _records(
        feed,
        headway_model="legacy",
        time_window={"start": "010:00:00", "end": "019:00:00"},
    )
    plain = _records(
        feed,
        headway_model="legacy",
        time_window={"start": "10:00:00", "end": "19:00:00"},
    )
    assert written == plain
    assert {r["headway_min"] for r in written} == {45.0}  # 540 minutes / 12


@pytest.mark.parametrize("model", MODELS)
def test_stop_times_written_with_three_digit_hours_are_read_as_their_hours(
    tmp_path: Path, model: dict[str, Any]
) -> None:
    """``007:10:00`` is 07:10 to gtfs-kit and to pandas; legacy compared it as text
    and counted none of them."""
    times = [_clock(7 * 60 + 10 * i) for i in range(12)]
    plain = _zip(tmp_path / "plain.zip", _files(times))
    zeroed = _zip(tmp_path / "zeroed.zip", _files(["0" + t for t in times]))
    window = {"time_window": {"start": "07:00:00", "end": "19:00:00"}}
    records = _records(zeroed, **window, **model)
    assert records == _records(plain, **window, **model)
    # S1 is where every trip starts (S2, its last stop, is no departure under
    # legacy_corrected).
    assert records[0]["raw_stop_id"] == "S1" and records[0]["headway_min"] is not None


# A time as feeds write it (unpadded, past 24, with a leading zero too many) and as
# they should not.
CLOCK = st.builds(
    lambda h, m, s: f"{h}:{m:02d}:{s:02d}",
    st.integers(0, 30),
    st.integers(0, 59),
    st.integers(0, 59),
)
TIME = st.one_of(
    CLOCK,
    CLOCK.map(lambda t: "0" + t),
    CLOCK.map(lambda t: "00" + t),
    st.sampled_from(
        [
            "",
            " 07:00:00",
            "07:00",
            "7h",
            "25:30:00",
            "100:00:00",
            "07:00:00.5",
            "-1:00:00",
            "+7:00:00",
            "07:75:00",
            "٠٧:00:00",
            "99999999999999999999:00:00",
        ]
    ),
    st.text(max_size=12),
)


@pytest.mark.parametrize("model", MODELS)
def test_an_hour_too_large_for_pandas_is_no_time(
    tmp_path: Path, model: dict[str, Any]
) -> None:
    """``pd.to_timedelta`` raised ``OverflowError`` on a twenty-digit hour, though told
    to coerce, and the run failed uncoded: the stop time is one no reader can use."""
    huge = "99999999999999999999:00:00"
    feed = _zip(tmp_path / "f.zip", _files([huge, *EVERY_10]))
    plain = _zip(tmp_path / "p.zip", _files(EVERY_10))
    for interpolate in (False, True):
        records = _records(feed, interpolate_stop_times=interpolate, **model)
        assert records == _records(plain, interpolate_stop_times=interpolate, **model)


@pytest.mark.parametrize("model", ["legacy", "legacy_corrected"])
@pytest.mark.parametrize("start", ["", "7h", "07:00"])
def test_legacy_reads_a_frequency_whose_time_is_not_one_as_no_frequency(
    tmp_path: Path, model: str, start: str
) -> None:
    """Legacy's frequency weighting read the times with ``int()`` and failed the run
    uncoded on a blank or a typo; gtfs-kit's expansion skips such a row, and so does
    the weighting now."""
    rows = [["T0", start, "11:00:00", "600"]]
    feed = _zip(tmp_path / "f.zip", _files(EVERY_10, frequencies=rows))
    plain = _zip(tmp_path / "p.zip", _files(EVERY_10))
    window = {"time_window": {"start": "07:00:00", "end": "19:00:00"}}
    assert _records(feed, headway_model=model, **window) == _records(
        plain, headway_model=model, **window
    )


FREQUENCY = st.tuples(TIME, TIME, st.sampled_from(["600", "0", "", "x", "40000"]))


@given(
    departures=st.lists(TIME, min_size=1, max_size=8),
    bounds=st.tuples(TIME, TIME) | st.just(("07:00:00", "19:00:00")),
    frequencies=st.none() | st.lists(FREQUENCY, min_size=1, max_size=2),
    model=st.sampled_from(MODELS),
    interpolate=st.booleans(),
)
def test_random_time_strings_are_measured_or_refused_with_a_code(
    departures: list[str],
    bounds: tuple[str, str],
    frequencies: list[tuple[str, str, str]] | None,
    model: dict[str, Any],
    interpolate: bool,
) -> None:
    """A window the loader cannot measure is refused when it is set (the routes answer
    ``gtfs_service_day_invalid``); any stop time, or a frequency's times, is measured,
    or the run says why."""
    try:
        window = TimeOfDayWindow(start=bounds[0], end=bounds[1])
    except ValidationError:
        event("window refused")
        return
    rows = None if frequencies is None else [["T0", *f] for f in frequencies]
    with tempfile.TemporaryDirectory() as tmp:
        feed = _zip(Path(tmp) / "f.zip", _files(departures, frequencies=rows))
        try:
            records = _records(
                feed, time_window=window, interpolate_stop_times=interpolate, **model
            )
        except Exception as exc:
            if _code(exc) is None:
                raise
            event(f"error {_code(exc)}")
            return
    event("stops" if records else "no stop")


@given(
    minutes=st.lists(st.integers(0, 30 * 60), min_size=2, max_size=8),
    zeros=st.lists(st.integers(0, 2), min_size=10, max_size=10),
    model=st.sampled_from(MODELS),
)
@pytest.mark.pipeline
def test_leading_zeros_beyond_two_digits_change_no_measurement(
    minutes: list[int], zeros: list[int], model: dict[str, Any]
) -> None:
    """The same feed and window, with zeros written before some of their hours."""
    times = [_clock(m) for m in minutes]
    window = ("07:00:00", "19:00:00")
    with tempfile.TemporaryDirectory() as tmp:
        plain = _zip(Path(tmp) / "plain.zip", _files(times))
        zeroed = _zip(
            Path(tmp) / "zeroed.zip",
            _files(["0" * z + t for z, t in zip(zeros, times, strict=False)]),
        )
        bounds = [
            {"start": window[0], "end": window[1]},
            {"start": "0" * zeros[-2] + window[0], "end": "0" * zeros[-1] + window[1]},
        ]
        assert _records(zeroed, time_window=bounds[1], **model) == _records(
            plain, time_window=bounds[0], **model
        )


# ---------------------------------------------------------------------
# A feed listed twice.
# ---------------------------------------------------------------------


def _zip_of_feeds(tmp: Path) -> tuple[Path, Path]:
    """A zip of two feeds (one line each, its own stops), and the first of them as a
    file of its own."""
    first = _zip(tmp / "a.zip", _files(EVERY_10))
    second = _zip(tmp / "b.zip", _files(EVERY_10, stops=("S3", "S4")))
    nested = _zip(
        tmp / "ptv.zip",
        {
            "1/google_transit.zip": first.read_bytes(),
            "2/google_transit.zip": second.read_bytes(),
        },
    )
    return nested, first


def _ids(feed_paths: list[Path], **params: Any) -> list[str]:
    loader_params = GtfsLoaderParams(
        feature_type_id=FEATURE_TYPE_ID,
        feed_paths=[str(p) for p in feed_paths],
        representative_date=MONDAY,
        **params,
    )
    return [
        r.namespaced_stop_id
        for r in GtfsLoader()._load_and_compute(loader_params, AREA)
    ]


@pytest.mark.parametrize("nested_first", [True, False])
def test_a_zip_of_feeds_beside_one_of_its_feeds_measures_that_feed_once(
    tmp_path: Path, nested_first: bool
) -> None:
    nested, inner = _zip_of_feeds(tmp_path)
    feeds = [nested, inner] if nested_first else [inner, nested]
    ids = _ids(feeds)
    assert len(ids) == len(set(ids)) == 4
    assert sorted(ids) == sorted(_ids([nested]))


def test_a_zip_of_feeds_holding_one_feed_twice_measures_it_once(
    tmp_path: Path,
) -> None:
    _, inner = _zip_of_feeds(tmp_path)
    twice = _zip(
        tmp_path / "twice.zip",
        {"1/f.zip": inner.read_bytes(), "2/f.zip": inner.read_bytes()},
    )
    assert sorted(_ids([twice])) == sorted(_ids([inner]))


def test_a_zip_of_feeds_beside_one_of_its_feeds_on_other_days_is_refused(
    tmp_path: Path,
) -> None:
    from ghsci.loaders.builtins._gtfs_days import FeedDates

    nested, inner = _zip_of_feeds(tmp_path)
    with pytest.raises(GtfsSameFeedTwice) as raised:
        _ids(
            [nested, inner],
            feed_dates={str(inner): FeedDates(representative_date="20260505")},
        )
    assert raised.value.error_code == "gtfs_service_day_invalid"


def _entry(days: str | None, **feed: Any) -> dict[str, Any]:
    return {**feed, **({"representative_date": days} if days else {})}


CATALOGUE = {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-1"}}


@pytest.mark.parametrize(
    "entries",
    [
        [_entry("20260504", **CATALOGUE), _entry("20260511", **CATALOGUE)],
        [_entry("20260504", **CATALOGUE), _entry(None, **CATALOGUE)],
        [
            _entry("20260504", source_path="a.zip"),
            _entry("20260511", source_path="a.zip"),
        ],
    ],
    ids=["other days", "days and none", "one upload"],
)
def test_one_feed_added_twice_with_different_days_is_refused(
    entries: list[dict[str, Any]],
) -> None:
    with pytest.raises(UnresolvableConfigError, match="twice") as raised:
        days_of_entries(entries, 2026)
    assert raised.value.context["error_code"] == "gtfs_service_day_invalid"


def test_one_feed_added_twice_on_the_same_days_is_measured_on_them() -> None:
    entries = [_entry("20260504", **CATALOGUE), _entry("20260504", **CATALOGUE)]
    assert days_of_entries(entries, 2026) == {"representative_date": "20260504"}
    other = [*entries, _entry("20260511", source_path="b.zip")]
    assert days_of_entries(other, 2026)["feed_dates"] == {
        "fetch:mobilitydatabase:mdb-1": {
            "representative_date": "20260504",
            "date_range": None,
        },
        "b.zip": {"representative_date": "20260511", "date_range": None},
    }


# ---------------------------------------------------------------------
# Extended route types.
# ---------------------------------------------------------------------


def test_the_extended_table_has_suburban_rail_metro_underground_and_monorail() -> None:
    """Google's extended route types: 300 suburban railway, 400-404 urban railway
    (metro, underground), 405 monorail, 500 metro, 600 underground."""
    assert [base_route_type(t) for t in (300, 400, 401, 402, 403, 404)] == [
        2,
        1,
        1,
        1,
        1,
        1,
    ]
    assert [base_route_type(t) for t in (405, 500, 600)] == [12, 1, 1]


def test_a_v1_filter_reads_the_completed_table() -> None:
    routes = [
        ("sub", 300, None),
        ("mono", 405, None),
        ("m", 500, None),
        ("u", 600, None),
    ]

    def kept(*types: int) -> set[str]:
        return RouteFilter(frozenset(types), base_mode=True).route_ids(routes, [])

    assert kept(1) == {"m", "u"}
    assert kept(2) == {"sub"}
    assert kept(12) == {"mono"}
    assert RouteFilter(frozenset({1, 2, 12})).route_ids(routes, []) == set()


def test_a_calendar_too_long_is_still_refused_by_name(tmp_path: Path) -> None:
    """Cut to 1900-2199, a row from year 1 to 9999 still covers more years than any
    real feed when no study year bounds it."""
    feed = _zip(
        tmp_path / "f.zip",
        _files(EVERY_10, calendar=[["W", *"1111111", "00010101", "99991231"]]),
    )
    with pytest.raises(GtfsFeedRefused):
        feed_profile(feed)
    assert min(feed_profile(feed, anchor(1900, 45.0))) == date(1900, 1, 1)
