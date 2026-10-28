"""Tier 2 — the legacy headway counter with the places where it depends on how the feed is
written put right (``headway_model="legacy_corrected"``).

Legacy counts the departures in the window per stop, direction, mode and date and takes
``round(window_minutes / n)``. Two of its rules depend on how a feed is WRITTEN, not on its
service: times compared as text (``7:15:00`` is outside ``['07:00:00', '19:00:00')``) and every
stop time counted as a departure (the last stop of a trip too). A third, a trip with no
``direction_id`` pooled with every other, is not put right (no established tool infers the
direction) but made visible: the stops it touches are returned with ``directions_labelled`` False.
Each test below builds a small feed that exposes one of them and pins what the legacy counter gives
(a defect, not a target; the numbers were checked against legacy's own function) and what the
corrected one gives. In a feed with a terminal that has as many arrivals as departures, written the
way legacy expects, both give the same headways.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest
import shapely.geometry as sg

from ghsci.indicators.builtins._accessibility_config import DESTINATION_CATEGORIES
from ghsci.indicators.builtins.accessibility import _matches_predicate
from ghsci.indicators.methodology import resolve_methodology
from ghsci.loaders.builtins._gtfs_legacy_headway import legacy_stop_stats
from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams

pytestmark = pytest.mark.unit

WEEK = ["20250505", "20250506", "20250507", "20250508", "20250509"]  # Monday to Friday
WINDOW = ("07:00:00", "19:00:00")
EVERY_20 = [7 * 60 + 20 * k for k in range(36)]  # 07:00, 07:20, ... 18:40: 36 a day


def _time(minutes: int, *, padded: bool = True) -> str:
    h, m = divmod(minutes, 60)
    return f"{h:02d}:{m:02d}:00" if padded else f"{h}:{m:02d}:00"


def _feed(
    trips: list[dict[str, Any]],
    stop_times: list[dict[str, Any]],
    *,
    calendar: list[dict[str, Any]] | None = None,
    route_types: dict[str, int] | None = None,
) -> SimpleNamespace:
    weekdays = dict.fromkeys(
        ["monday", "tuesday", "wednesday", "thursday", "friday"], 1
    ) | {"saturday": 0, "sunday": 0}
    calendar = calendar or [
        {"service_id": "W", "start_date": 20250101, "end_date": 20251231, **weekdays}
    ]
    routes = sorted({t["route_id"] for t in trips})
    return SimpleNamespace(
        calendar=pd.DataFrame(calendar),
        calendar_dates=None,
        frequencies=None,
        routes=pd.DataFrame(
            {
                "route_id": routes,
                "route_type": [(route_types or {}).get(r, 3) for r in routes],
            }
        ),
        trips=pd.DataFrame(trips),
        stop_times=pd.DataFrame(stop_times),
    )


def _line(
    name: str,
    stops: list[str],
    starts: list[int],
    *,
    route: str = "R",
    direction: float | None = 0.0,
    padded: bool = True,
    service: str = "W",
    pickup: dict[str, int] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """One trip per start minute along ``stops`` (five minutes between stops)."""
    trips, stop_times = [], []
    for i, start in enumerate(starts):
        trip = f"{name}{i}"
        trips.append(
            {
                "trip_id": trip,
                "route_id": route,
                "service_id": service,
                **({} if direction is None else {"direction_id": direction}),
            }
        )
        for k, stop in enumerate(stops):
            row: dict[str, Any] = {
                "trip_id": trip,
                "stop_id": stop,
                "stop_sequence": k + 1,
                "departure_time": _time(start + 5 * k, padded=padded),
            }
            if pickup is not None:
                row["pickup_type"] = pickup.get(stop, 0)
            stop_times.append(row)
    return trips, stop_times


def _stats(feed: SimpleNamespace, **override: Any) -> dict[str, float]:
    kwargs: dict[str, Any] = {
        "dates": WEEK,
        "time_start": WINDOW[0],
        "time_end": WINDOW[1],
        "split_directions": True,
    }
    kwargs.update(override)
    stats = legacy_stop_stats(feed, **kwargs)
    return {
        str(s): float(h)
        for s, h in zip(stats["stop_id"], stats["mean_headway"], strict=True)
    }


def _two_way(*, direction: bool, padded: bool = True) -> SimpleNamespace:
    """A street A - B - C served both ways every 20 minutes (36 a day each way)."""
    out_trips, out_times = _line(
        "o",
        ["A", "B", "C"],
        EVERY_20,
        direction=0.0 if direction else None,
        padded=padded,
    )
    in_trips, in_times = _line(
        "i",
        ["C", "B", "A"],
        EVERY_20,
        direction=1.0 if direction else None,
        padded=padded,
    )
    return _feed(out_trips + in_trips, out_times + in_times)


# ---------------------------------------------------------------------------
# A feed written the way legacy expects: the two counters agree
# ---------------------------------------------------------------------------


def _frame(feed: SimpleNamespace, **override: Any) -> pd.DataFrame:
    kwargs: dict[str, Any] = {
        "dates": WEEK,
        "time_start": WINDOW[0],
        "time_end": WINDOW[1],
        "split_directions": True,
        "corrected": True,
    }
    kwargs.update(override)
    return legacy_stop_stats(feed, **kwargs).set_index("stop_id")


def test_a_clean_feed_has_the_same_headways_under_both_counters() -> None:
    feed = _two_way(direction=True)
    legacy, corrected = _stats(feed), _stats(feed, corrected=True)
    # B: 36 a day each way -> round(720 / 36) = 20 minutes, the lower direction
    assert legacy["B"] == corrected["B"] == 20.0
    assert legacy == corrected  # each end stop has as many arrivals as departures here


# ---------------------------------------------------------------------------
# Times are times (DC-6)
# ---------------------------------------------------------------------------


def test_unpadded_hours_lose_the_morning_under_legacys_text_comparison_and_not_here() -> (
    None
):
    """GTFS allows ``H:MM:SS``. As text ``'7:20:00'`` is not below ``'19:00:00'``, so the 07:00-09:59
    departures vanish: B keeps the 27 from 10:00 on, round(720 / 27) = 27 a minute apart."""
    feed = _two_way(direction=True, padded=False)
    assert _stats(feed)["B"] == 27.0  # legacy: the morning is lost
    assert _stats(feed, corrected=True)["B"] == 20.0  # all 36 count


def test_a_time_past_midnight_is_after_the_window_not_before_its_end() -> None:
    trips, times = _line("n", ["A", "B"], [24 * 60 + 30])  # 24:30:00
    feed = _feed(trips, times)
    assert _stats(feed, corrected=True) == {}  # outside the window, as legacy has it
    wide = _stats(feed, corrected=True, time_start="23:00:00", time_end="30:00:00")
    assert wide == {"A": 60.0 * 7}  # the whole window of seven hours, one departure


def test_the_window_includes_its_start_and_not_its_end() -> None:
    """06:59:59 is before the window, 07:00:00 and 18:59:59 in it, 19:00:00 out: two departures,
    round(720 / 2) = 360."""
    trips, times = _line("w", ["A", "B"], [0, 0, 0, 0], direction=0.0)
    for row, t in zip(
        [r for r in times if r["stop_id"] == "A"],
        ["06:59:59", "07:00:00", "18:59:59", "19:00:00"],
        strict=True,
    ):
        row["departure_time"] = t
    feed = _feed(trips, times)
    assert _stats(feed, corrected=True) == {"A": 360.0}
    assert _stats(feed)["A"] == 360.0  # legacy's window is the same


def test_a_blank_departure_time_is_not_a_departure() -> None:
    """One outbound departure at B has no time: 35 of 36 count, round(720 / 35) = 21."""
    trips, times = _line("o", ["A", "B", "C"], EVERY_20, direction=0.0)
    feed = _feed(trips, times)
    feed.stop_times.loc[
        (feed.stop_times["trip_id"] == "o3") & (feed.stop_times["stop_id"] == "B"),
        "departure_time",
    ] = None
    assert _stats(feed)["B"] == 21.0
    assert _stats(feed, corrected=True)["B"] == 21.0


# ---------------------------------------------------------------------------
# A direction that is not known is said so (DC-7: made visible, not inferred)
# ---------------------------------------------------------------------------


def test_a_feed_with_direction_id_on_every_trip_has_every_stop_labelled() -> None:
    frame = _frame(_two_way(direction=True))
    assert frame["directions_labelled"].all()
    assert "directions_labelled" not in legacy_stop_stats(
        _two_way(direction=True),
        dates=WEEK,
        time_start=WINDOW[0],
        time_end=WINDOW[1],
        split_directions=True,
    )


@pytest.mark.parametrize("column", [True, False])
def test_a_feed_with_no_direction_id_is_pooled_as_legacy_does_and_every_stop_says_so(
    column: bool,
) -> None:
    """Legacy puts every trip with no ``direction_id`` in direction -1: the street's two directions
    are one group, 72 departures, round(720 / 72) = 10 where each direction has 20. gtfs-kit and
    ArcGIS pool too and no established tool infers a direction, so the corrected counter keeps the
    number and flags the stops: the headway there is not a headway of a direction."""
    feed = _two_way(direction=False)
    if column:
        feed.trips["direction_id"] = float("nan")  # the column is there and empty
    assert _stats(feed)["B"] == 10.0
    frame = _frame(feed)
    assert frame.loc["B", "mean_headway"] == 10.0
    assert not frame["directions_labelled"].any()


def test_a_trip_with_no_direction_id_flags_only_the_stops_it_serves() -> None:
    labelled_trips, labelled_times = _line(
        "a", ["A", "B", "C"], EVERY_20, direction=0.0
    )
    odd_trips, odd_times = _line(
        "x", ["X", "Y", "Z"], EVERY_20[:1], route="Q", direction=None
    )
    feed = _feed(
        labelled_trips + odd_trips,
        labelled_times + odd_times,
        route_types={"Q": 3},
    )
    frame = _frame(feed)
    assert dict(frame["directions_labelled"]) == {
        "A": True,
        "B": True,
        "X": False,
        "Y": False,
    }
    # nothing else moves: the headways are what legacy gives (Z, the last stop, aside)
    legacy = _stats(feed)
    assert {s: h for s, h in _stats(feed, corrected=True).items()} == {
        s: h for s, h in legacy.items() if s != "Z" and s != "C"
    }


def test_a_stop_in_two_modes_is_flagged_when_either_has_a_counted_departure_with_no_direction() -> (
    None
):
    """A bus line with ``direction_id`` and a tram line without one share the stop B: the stop's
    headway is the lowest of the two modes', and it is flagged because one of them is pooled."""
    bus_trips, bus_times = _line(
        "b", ["A", "B", "C"], EVERY_20, route="R", direction=0.0
    )
    tram_trips, tram_times = _line(
        "t", ["X", "B", "Y"], EVERY_20, route="T", direction=None
    )
    feed = _feed(bus_trips + tram_trips, bus_times + tram_times, route_types={"T": 0})
    frame = _frame(feed)
    assert frame.loc["B", "mean_headway"] == 20.0
    assert not frame.loc["B", "directions_labelled"]
    assert frame.loc["A", "directions_labelled"]  # only the bus serves it
    assert not frame.loc["X", "directions_labelled"]


def test_a_trip_that_is_not_counted_does_not_flag_anything() -> None:
    """The flag is about the departures that count: a trip of a route type with no mode, and a
    trip whose service runs on none of the requested dates, are not counted."""
    labelled_trips, labelled_times = _line(
        "a", ["A", "B", "C"], EVERY_20, direction=0.0
    )
    mode_less_trips, mode_less_times = _line(
        "m", ["A", "B"], EVERY_20[:1], route="Q", direction=None
    )
    never_trips, never_times = _line(
        "n", ["A", "B"], EVERY_20[:1], route="R", direction=None, service="N"
    )
    sunday_only = {
        "service_id": "N",
        "start_date": 20250101,
        "end_date": 20251231,
        "monday": 0,
        "tuesday": 0,
        "wednesday": 0,
        "thursday": 0,
        "friday": 0,
        "saturday": 0,
        "sunday": 1,
    }
    weekdays = dict.fromkeys(
        ["monday", "tuesday", "wednesday", "thursday", "friday"], 1
    ) | {"saturday": 0, "sunday": 0}
    feed = _feed(
        labelled_trips + mode_less_trips + never_trips,
        labelled_times + mode_less_times + never_times,
        calendar=[
            {
                "service_id": "W",
                "start_date": 20250101,
                "end_date": 20251231,
                **weekdays,
            },
            sunday_only,
        ],
        route_types={"Q": 715},
    )
    assert _frame(feed)["directions_labelled"].all()


def test_a_feed_with_direction_id_on_some_trips_only_is_read_as_legacy_reads_it() -> (
    None
):
    """Two trips have no ``direction_id``: each labelled direction keeps 35 of its 36 departures
    (round(720 / 35) = 21) and the two are a group of their own, as in legacy; the stops they serve
    are flagged."""
    feed = _two_way(direction=True)
    feed.trips.loc[feed.trips["trip_id"].isin(["o0", "i0"]), "direction_id"] = float(
        "nan"
    )
    assert _stats(feed)["B"] == 21.0
    frame = _frame(feed)
    assert frame.loc["B", "mean_headway"] == 21.0
    assert not frame[
        "directions_labelled"
    ].any()  # all three stops are served by those two trips


def test_pooling_the_directions_is_still_the_projects_choice() -> None:
    feed = _two_way(direction=False)
    assert _stats(feed, corrected=True, split_directions=False)["B"] == 10.0


# ---------------------------------------------------------------------------
# A departure is a departure (AP-10)
# ---------------------------------------------------------------------------


def test_the_last_stop_of_a_trip_is_not_a_departure() -> None:
    """A one-way line A - B - T: nobody boards at T. Legacy counts the arrivals there (36 a day, 20
    minutes); here T has no departure at all and B and A are unchanged."""
    trips, times = _line("t", ["A", "B", "T"], EVERY_20, direction=0.0)
    feed = _feed(trips, times)
    assert _stats(feed)["T"] == 20.0
    corrected = _stats(feed, corrected=True)
    assert "T" not in corrected
    assert corrected["A"] == corrected["B"] == 20.0


def test_the_last_stop_is_the_one_with_the_highest_sequence_number_not_the_last_row_or_text() -> (
    None
):
    """Twelve stops, ``stop_sequence`` read from a file as text ("10" sorts before "2" as text), the
    rows in any order: the twelfth is the last stop, the ninth is not."""
    stops = [f"S{k}" for k in range(1, 13)]
    trips, times = _line("l", stops, EVERY_20[:1], direction=0.0)
    for row in times:
        row["stop_sequence"] = str(row["stop_sequence"])
    feed = _feed(trips, times)
    feed.stop_times = feed.stop_times.sample(frac=1, random_state=3)
    corrected = _stats(feed, corrected=True)
    assert "S12" not in corrected
    assert set(corrected) == set(stops[:-1])


def test_a_row_with_no_stop_sequence_is_not_a_stop_time_of_the_trip() -> None:
    """A(1), B(no sequence), C(3): the row without one would sort last and become the trip's last
    stop; it is left out, so C is the last stop and A is a departure."""
    trips, times = _line("g", ["A", "B", "C"], EVERY_20[:1], direction=0.0)
    times[1]["stop_sequence"] = None
    feed = _feed(trips, times)
    assert set(_stats(feed, corrected=True)) == {"A"}


def test_stop_times_in_any_order_give_the_same_headways() -> None:
    """GTFS does not require ``stop_times`` to be sorted: the last stop of a trip is the one with the
    highest ``stop_sequence``, not the last row."""
    feed = _two_way(direction=True)
    shuffled = _two_way(direction=True)
    shuffled.stop_times = shuffled.stop_times.sample(frac=1, random_state=7)
    assert _stats(shuffled, corrected=True) == _stats(feed, corrected=True)


def test_a_stop_where_nobody_can_board_is_not_a_departure() -> None:
    """``pickup_type`` 1: the vehicle stops and takes nobody on. B's pickup is not allowed on every
    other trip, so 18 boardable departures a day: round(720 / 18) = 40."""
    trips, times = _line("p", ["A", "B", "C"], EVERY_20, direction=0.0)
    for row in times:
        if row["stop_id"] == "B":
            row["pickup_type"] = 1 if int(row["trip_id"][1:]) % 2 else 0
        else:
            row["pickup_type"] = 0
    feed = _feed(trips, times)
    assert _stats(feed)["B"] == 20.0  # legacy: all 36 count
    assert _stats(feed, corrected=True)["B"] == 40.0


# ---------------------------------------------------------------------------
# A stop served one weekday in five (DC-8): the counter reports it, the gate reads it
# ---------------------------------------------------------------------------


def test_a_stop_served_one_weekday_in_five_has_that_days_headway_and_a_fifth_of_the_coverage() -> (
    None
):
    """The headway is averaged over the dates the stop is served (legacy's rule, kept): 20 minutes
    on its one day. What tells it from a daily stop is ``service_coverage`` (0.2), which the
    methodology's ``gtfs_coverage_gate`` reads: ``v1`` (0.8) keeps it out of the frequent stops,
    ``legacy_v4_16`` (no gate) does not."""
    monday_only = [
        {
            "service_id": "M",
            "start_date": 20250101,
            "end_date": 20251231,
            "monday": 1,
            "tuesday": 0,
            "wednesday": 0,
            "thursday": 0,
            "friday": 0,
            "saturday": 0,
            "sunday": 0,
        }
    ]
    trips, times = _line("m", ["A", "B", "C"], EVERY_20, direction=0.0, service="M")
    feed = _feed(trips, times, calendar=monday_only)
    for corrected in (False, True):
        stats = legacy_stop_stats(
            feed,
            dates=WEEK,
            time_start=WINDOW[0],
            time_end=WINDOW[1],
            split_directions=True,
            corrected=corrected,
        ).set_index("stop_id")
        assert stats.loc["B", "mean_headway"] == 20.0
        assert stats.loc["B", "service_coverage"] == pytest.approx(0.2)
    dest = next(
        d
        for d in DESTINATION_CATEGORIES
        if d.predicate_kind == "headway_le" and str(d.criterion) == "20"
    )
    stop = SimpleNamespace(
        type_slug="pt_stop",
        attributes_json={"headway_min": 20.0, "service_coverage": 0.2},
    )
    assert _matches_predicate(stop, dest, resolve_methodology("legacy_v4_16")) is True
    assert _matches_predicate(stop, dest, resolve_methodology("v1")) is False


# ---------------------------------------------------------------------------
# frequencies.txt, and the defects together
# ---------------------------------------------------------------------------


def test_a_feed_with_unpadded_hours_and_no_direction_id_is_read_right_where_it_can_be() -> (
    None
):
    feed = _two_way(direction=False, padded=False)
    # legacy: the morning lost (27 each way) and the two ways pooled: 54 a day -> round(720 / 54) = 13
    assert _stats(feed)["B"] == 13.0
    # corrected: all 72 departures count, pooled as legacy pools them: round(720 / 72) = 10, flagged
    assert _stats(feed, corrected=True)["B"] == 10.0
    assert not _frame(feed)["directions_labelled"].any()


def test_a_feed_with_a_frequencies_entry_keeps_its_stops_headway_under_the_corrected_counter() -> (
    None
):
    """``frequencies.txt`` still replaces the count of its trips' stops (legacy's rule), now on the
    stops where a rider can board: 600 s over the 12 hours of the window is a headway of 10 minutes."""
    trips, times = _line("f", ["A", "B", "C"], [7 * 60], direction=0.0)
    feed = _feed(trips, times)
    feed.frequencies = pd.DataFrame(
        [
            {
                "trip_id": "f0",
                "start_time": "07:00:00",
                "end_time": "19:00:00",
                "headway_secs": 600,
            }
        ]
    )
    for corrected in (False, True):
        got = _stats(feed, corrected=corrected)
        assert got["A"] == got["B"] == 10.0
    assert "C" in _stats(feed)  # legacy keeps the last stop of the frequency trip
    assert "C" not in _stats(feed, corrected=True)  # nobody boards there
    assert _frame(feed)["directions_labelled"].all()


def test_a_frequency_entry_of_a_trip_with_no_direction_id_flags_its_stops() -> None:
    """A frequency trip each way, 600 s and 1800 s, neither with a ``direction_id``: one group, as
    in legacy (the average, 20 minutes), and the stops say so."""
    out_trips, out_times = _line("f", ["A", "B", "C"], [7 * 60], direction=None)
    in_trips, in_times = _line("g", ["C", "B", "A"], [7 * 60], direction=None)
    feed = _feed(out_trips + in_trips, out_times + in_times)
    feed.frequencies = pd.DataFrame(
        [
            {
                "trip_id": trip,
                "start_time": "07:00:00",
                "end_time": "19:00:00",
                "headway_secs": secs,
            }
            for trip, secs in (("f0", 600), ("g0", 1800))
        ]
    )
    assert _stats(feed)["B"] == 20.0
    frame = _frame(feed)
    assert frame.loc["B", "mean_headway"] == 20.0
    assert not frame.loc["B", "directions_labelled"]


# ---------------------------------------------------------------------------
# Through the loader, on a zipped feed and on a real one
# ---------------------------------------------------------------------------

BUNDLED = (
    Path(__file__).parents[2]
    / "src/ghsci/loaders/data/las_palmas_gtfs_guaguas_20230222.zip"
)
GOLDEN = json.loads(
    (
        Path(__file__).parent.parent / "fixtures" / "gtfs_legacy_headway_golden.json"
    ).read_text()
)


def _zipped(feed: SimpleNamespace, path: Path) -> Path:
    stops = sorted(set(feed.stop_times["stop_id"]))
    tables = {
        "agency": pd.DataFrame(
            [
                {
                    "agency_id": "A",
                    "agency_name": "A",
                    "agency_url": "http://a",
                    "agency_timezone": "Atlantic/Canary",
                }
            ]
        ),
        "stops": pd.DataFrame(
            [
                {
                    "stop_id": s,
                    "stop_name": s,
                    "stop_lat": 28.10 + 0.001 * i,
                    "stop_lon": -15.43,
                }
                for i, s in enumerate(stops)
            ]
        ),
        "routes": feed.routes.assign(
            agency_id="A", route_short_name=feed.routes["route_id"]
        ),
        "trips": feed.trips,
        "stop_times": feed.stop_times.assign(
            arrival_time=feed.stop_times["departure_time"]
        ),
        "calendar": feed.calendar,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, table in tables.items():
            z.writestr(f"{name}.txt", table.to_csv(index=False))
    path.write_bytes(buffer.getvalue())
    return path


def _loader_records(path: Path, model: str, **extra: Any) -> dict[str, Any]:
    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(path)],
        representative_date=extra.pop("representative_date", "20250507"),
        date_range=extra.pop("date_range", ("20250505", "20250510")),  # type: ignore[arg-type]
        time_window=extra.pop("time_window", {"start": WINDOW[0], "end": WINDOW[1]}),  # type: ignore[arg-type]
        headway_model=model,  # type: ignore[arg-type]
        **extra,
    )
    records = GtfsLoader()._compute_one_feed(  # noqa: SLF001
        feed_path=path, params=params, region_polygon=sg.box(-16, 27, -15, 29)
    )
    return {r.raw_stop_id: r for r in records}


def _loader_headways(path: Path, model: str, **extra: Any) -> dict[str, float | None]:
    return {s: r.headway_min for s, r in _loader_records(path, model, **extra).items()}


def test_the_loader_reads_unpadded_hours_right_and_stores_the_unknown_direction_on_the_stops(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Both defects at once, through the loader: legacy 13 minutes (the morning lost, the two ways
    pooled), corrected 10 (all 72 departures, pooled as legacy pools them) with every stop stored with
    ``split_directions`` false and one warning that says how many; a project that pools on purpose
    gets the same number."""
    path = _zipped(_two_way(direction=False, padded=False), tmp_path / "feed.zip")
    assert _loader_headways(path, "legacy")["B"] == 13.0
    with caplog.at_level("WARNING"):
        records = _loader_records(path, "legacy_corrected")
    assert records["B"].headway_min == 10.0
    assert {r.split_directions for r in records.values()} == {False}
    assert "3 of 3 stops have a counted departure from a trip with no direction_id" in (
        caplog.text
    )
    legacy_records = _loader_records(path, "legacy")
    assert {r.split_directions for r in legacy_records.values()} == {
        True
    }  # legacy's label, unchanged


def test_the_loader_stores_split_directions_true_where_every_counted_trip_has_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = _zipped(_two_way(direction=True), tmp_path / "labelled.zip")
    with caplog.at_level("WARNING"):
        records = _loader_records(path, "legacy_corrected")
    assert {r.split_directions for r in records.values()} == {True}
    assert "no direction_id" not in caplog.text
    # a project that pools the directions says so on every stop, labelled or not
    pooled = _loader_records(path, "legacy_corrected", legacy_no_direction_split=True)
    assert {r.split_directions for r in pooled.values()} == {False}


def test_the_loader_counts_only_the_standard_route_types_under_the_corrected_model_too(
    tmp_path: Path,
) -> None:
    """Legacy has a mode for each of the ten standard route types and no other: a route of type 715
    (demand-responsive) has no stops in its table, and the corrected counter keeps that."""
    bus_trips, bus_times = _line("b", ["A", "B"], EVERY_20, route="R", direction=0.0)
    odd_trips, odd_times = _line("x", ["X", "Y"], EVERY_20, route="Q", direction=0.0)
    feed = _feed(bus_trips + odd_trips, bus_times + odd_times, route_types={"Q": 715})
    path = _zipped(feed, tmp_path / "modes.zip")
    assert {"X", "Y"} <= set(_loader_headways(path, "gtfs_kit"))
    # the route of type 715 is no mode under either; legacy counts the arrivals at B (the last
    # stop of the bus), the corrected counter does not
    legacy = _loader_headways(path, "legacy")
    assert legacy == {"A": 20.0, "B": 20.0}
    # B is still a served stop (an arrival is in the window) and has no departure to count
    assert _loader_headways(path, "legacy_corrected") == {"A": 20.0, "B": None}


@pytest.mark.pipeline
def test_the_corrected_counter_gives_a_headway_to_every_stop_of_a_real_feed() -> None:
    """The bundled Las Palmas feed: its columns are gtfs-kit's nullable ones (``pickup_type`` is an
    integer with missing values), which an empty-looking boardable set once hid. Padded times and a
    direction_id on every trip, so the corrected counter is legacy's except where a stop's arrivals
    at the end of trips no longer count: never a shorter headway, and the sets of stops within 20 and
    30 minutes are the same."""
    case = next(c for c in GOLDEN["cases"] if c["name"] == "las_palmas_2023_feed")
    window = {"start": case["window"][0], "end": case["window"][1]}
    kwargs: dict[str, Any] = {
        "representative_date": "20230405",
        "date_range": tuple(case["date_range"]),
        "time_window": window,
    }
    legacy = _loader_headways(BUNDLED, "legacy", **kwargs)
    records = _loader_records(BUNDLED, "legacy_corrected", **kwargs)
    corrected = {s: r.headway_min for s, r in records.items()}
    assert sorted(corrected) == sorted(legacy) and len(legacy) == 788
    assert all(h is not None for h in corrected.values())
    assert all(corrected[s] >= legacy[s] for s in legacy)  # type: ignore[operator]
    for cut in (20, 30):
        assert {s for s, h in legacy.items() if h <= cut} == {  # type: ignore[operator]
            s
            for s, h in corrected.items()
            if h <= cut  # type: ignore[operator]
        }
    assert all(
        r.split_directions for r in records.values()
    )  # direction_id on every trip


@pytest.mark.pipeline
def test_the_real_feed_without_its_direction_ids_is_pooled_and_every_stop_says_so(
    tmp_path: Path,
) -> None:
    """Las Palmas with the ``direction_id`` column removed (what a feed that leaves it out looks like):
    every counted departure is of a trip with none, so every stop is flagged, and the headways are
    legacy's pooled ones except at the ends of trips."""
    case = next(c for c in GOLDEN["cases"] if c["name"] == "las_palmas_2023_feed")
    kwargs: dict[str, Any] = {
        "representative_date": "20230405",
        "date_range": tuple(case["date_range"]),
        "time_window": {"start": case["window"][0], "end": case["window"][1]},
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(BUNDLED) as src, zipfile.ZipFile(buffer, "w") as out:
        for name in src.namelist():
            data = src.read(name)
            if name == "trips.txt":
                data = (
                    pd.read_csv(io.BytesIO(data), dtype=str)
                    .drop(columns=["direction_id"])
                    .to_csv(index=False)
                    .encode()
                )
            out.writestr(name, data)
    path = tmp_path / "no_direction.zip"
    path.write_bytes(buffer.getvalue())
    legacy = _loader_headways(path, "legacy", **kwargs)
    records = _loader_records(path, "legacy_corrected", **kwargs)
    assert not any(r.split_directions for r in records.values())
    assert all(records[s].headway_min >= legacy[s] for s in legacy)  # type: ignore[operator]
    assert legacy != _loader_headways(
        BUNDLED, "legacy", **kwargs
    )  # pooling changes the numbers


def test_the_parameter_takes_the_corrected_model_and_round_trips() -> None:
    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=["a.zip"],
        representative_date="20250507",
        headway_model="legacy_corrected",
    )
    dumped = params.model_dump(mode="json")
    assert dumped["headway_model"] == "legacy_corrected"
    assert GtfsLoaderParams.model_validate(dumped) == params


def test_an_unpadded_window_counts_the_legacy_departures_it_names(
    tmp_path: Path,
) -> None:
    """Review item 2: a window written "7:00:00" sorted after every "07:xx" time
    in the legacy text comparison, so every stop had a null headway; now it is
    read as 07:00:00."""
    trips, stop_times = _line("t", ["A", "B"], [7 * 60 + 30 * k for k in range(6)])
    path = _zipped(_feed(trips, stop_times), tmp_path / "feed.zip")
    window = {"start": "7:00:00", "end": "19:00:00"}
    assert _loader_headways(path, "legacy", time_window=window)["A"] == 120.0
