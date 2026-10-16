"""Tier 1 — the review of 2026-10-15, item 4: a stop served only by a
``frequencies.txt`` trip under legacy's counter.

The template trip's own times are ignored (GTFS Best Practices: "actual stop times
are ignored for trips referenced by frequencies.txt"; a template is often written at
00:00 or at the first departure). Legacy's counter gives such a stop the frequency's
headway, so the loader's served-stops gate and its ``num_trips`` must count the
frequency's departures, not the template's, and its coverage is the share of the
analysed days the trip runs on.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_gtfs_legacy_corrected import (
    _feed,
    _line,
    _loader_records,
    _zipped,
)

pytestmark = pytest.mark.unit

MONDAY = {"monday": 1, "tuesday": 0, "wednesday": 0, "thursday": 0, "friday": 0}


def _metro(tmp_path: Path, **calendar: int) -> Path:
    """Route type 1, trip f0 S1 05:00 -> S2 05:05, every 5 minutes 06:00-22:00."""
    trips, times = _line("f", ["S1", "S2", "S3"], [5 * 60], route="M")
    weekdays: dict[str, Any] = {
        "monday": 1,
        "tuesday": 1,
        "wednesday": 1,
        "thursday": 1,
        "friday": 1,
        "saturday": 0,
        "sunday": 0,
    } | calendar
    feed = _feed(
        trips,
        times,
        route_types={"M": 1},
        calendar=[
            {
                "service_id": "W",
                "start_date": 20250101,
                "end_date": 20251231,
                **weekdays,
            }
        ],
    )
    path = _zipped(feed, tmp_path / "f.zip")
    with zipfile.ZipFile(path) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    members["frequencies.txt"] = (
        b"trip_id,start_time,end_time,headway_secs\nf0,06:00:00,22:00:00,300\n"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    path.write_bytes(buffer.getvalue())
    return path


@pytest.mark.parametrize("model", ["legacy", "legacy_corrected"])
def test_a_stop_served_only_by_a_frequency_is_kept(tmp_path: Path, model: str) -> None:
    stops = _loader_records(_metro(tmp_path), model)
    assert {"S1", "S2"} <= set(stops)
    assert stops["S1"].headway_min == 5.0
    # 07:00 to 19:00, every 5 minutes: the frequency's departures, not the template.
    assert stops["S1"].num_trips >= 144


def test_a_frequency_trip_on_one_weekday_in_five_has_that_coverage(
    tmp_path: Path,
) -> None:
    path = _metro(tmp_path, **MONDAY)
    assert _loader_records(path, "legacy")["S1"].service_coverage == pytest.approx(0.2)
    assert _loader_records(path, "gtfs_kit")["S1"].service_coverage == pytest.approx(
        0.2
    )
