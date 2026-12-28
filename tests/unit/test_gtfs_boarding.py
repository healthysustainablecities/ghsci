"""GTFS service revision. Historical calls keep the original snapshot semantics."""

import zipfile
from pathlib import Path

import pytest

from tests.unit.test_gtfs_legacy_corrected import _feed, _line, _loader_records, _zipped

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("model", ["legacy", "gtfs_kit"])
def test_boarding_gate_and_historical_replay(tmp_path: Path, model: str) -> None:
    feed = _feed(
        *_line(
            "t",
            ["A", "B", "C", "D", "E"],
            [420, 435, 1140],
            pickup={"B": 1, "C": 2, "D": 3},
        )
    )
    path = _zipped(feed, tmp_path / "gate.zip")
    old = _loader_records(path, model)
    assert set(old) == set("ABCDE") and old["A"].num_trips == 3
    new = _loader_records(path, model, service_revision="boarding_2026")
    assert set(new) == {"A"}
    assert new["A"].num_trips == 2
    assert new["A"].headway_min == (360 if model == "legacy" else 15)


@pytest.mark.parametrize("model", ["legacy", "gtfs_kit"])
@pytest.mark.parametrize("mixed", [False, True])
def test_frequency_offsets_are_measured_before_window_and_pickup_filters(
    tmp_path: Path, model: str, mixed: bool
) -> None:
    feed = _feed(*_line("t", ["A", "B", "C"], [300], pickup={"A": 1}))
    path = _zipped(feed, tmp_path / "exact.zip")
    with zipfile.ZipFile(path, "a") as z:
        z.writestr(
            "frequencies.txt",
            "trip_id,start_time,end_time,headway_secs,exact_times\nt0,06:55:00,07:10:00,300,1\n"
            + ("t0,10:00:00,11:00:00,600,0\n" if mixed else ""),
        )

    def window(start: str, end: str) -> tuple[int, float | None]:
        rows = _loader_records(
            path,
            model,
            service_revision="boarding_2026",
            time_window={"start": start, "end": end},
        )
        assert set(rows) == {"B"}
        return rows["B"].num_trips, rows["B"].headway_min

    assert window("07:00:00", "07:15:00") == (3, 5.0)
    if mixed:
        assert window("10:00:00", "11:00:00") == (6, 10.0)


def test_revision_is_part_of_cache_key_and_snapshot_replay(tmp_path: Path) -> None:
    import json

    from ghsci.api.snapshot_rerun import _layer_facts
    from ghsci.loaders.builtins.gtfs import GtfsLoader
    from ghsci.loaders.builtins.kept_layers import KEPT_NAME, use_kept

    now = {"service_revision": "boarding_2026"}
    assert GtfsLoader.key_params(now) != GtfsLoader.key_params({})
    for original in (None, {}, now):
        entry = {"carried_over": False, "details": {}}
        if original is not None:
            entry["parameters"] = original
        facts = _layer_facts({"gtfs": entry})
        (tmp_path / KEPT_NAME).write_text(json.dumps(facts))
        _, params = use_kept([GtfsLoader], {"gtfs": now}, tmp_path)
        assert params["gtfs"] == (original or {})
        assert now["service_revision"] == "boarding_2026"


def test_calendar_reuse_keeps_date_weights_and_direction_minimum(
    tmp_path: Path,
) -> None:
    # Three ordinary dates, one day with an extra 07:10 trip and a cancellation.
    forward, calls = _line("f", ["001", "002"], [420, 460], padded=False)
    extra, more = _line("x", ["001", "002"], [430], service="X")
    reverse, others = _line("r", ["001", "002"], [420, 480], direction=1)
    feed = _feed(forward + extra + reverse, calls + more + others)
    path = _zipped(feed, tmp_path / "dates.zip")
    with zipfile.ZipFile(path, "a") as z:
        z.writestr(
            "calendar_dates.txt",
            "service_id,date,exception_type\nX,20250506,1\nW,20250507,2\n",
        )
    rows = _loader_records(path, "gtfs_kit", service_revision="boarding_2026")
    assert set(rows) == {"001"}
    stop = rows["001"]
    assert (
        stop.num_trips,
        stop.headway_min,
        stop.headway_p85,
        stop.service_coverage,
    ) == (5, 35, 40, 0.8)


def test_missing_direction_preserves_fallback_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    feed = _feed(*_line("s", ["S", "T"], [420, 420, 435], direction=None))
    path = _zipped(feed, tmp_path / "no_direction.zip")
    stop = _loader_records(path, "gtfs_kit", service_revision="boarding_2026")["S"]
    assert stop.split_directions is False
    assert stop.headway_min == 7.5
    assert "WITHOUT the direction split" in caplog.text


def test_approximate_template_is_never_an_extra_scheduled_trip(tmp_path: Path) -> None:
    scheduled, calls = _line("s", ["A", "B"], [420, 435])
    templates, times = _line("t", ["A", "B"], [425])
    path = _zipped(_feed(scheduled + templates, calls + times), tmp_path / "approx.zip")
    with zipfile.ZipFile(path, "a") as z:
        z.writestr(
            "frequencies.txt",
            "trip_id,start_time,end_time,headway_secs,exact_times\nt0,12:00:00,13:00:00,600,0\n",
        )
    stop = _loader_records(
        path,
        "legacy",
        service_revision="boarding_2026",
        time_window={"start": "07:00:00", "end": "08:00:00"},
    )["A"]
    assert (stop.num_trips, stop.headway_min) == (2, 30.0)
