"""Tier 1 — the review of 2026-10-15, items c, d and e: the routes a run measures.

e. Extended route types (100-1700, Google's HVT table; Swiss and German feeds) are
   dropped by legacy's ten modes, which is now said, and under ``v1`` count as their
   base mode, so a ``route_types`` filter selects them.
d. ``agency_ids`` on a feed whose routes leave ``agency_id`` out (allowed with one
   agency) keeps or drops the feed by the one agency in ``agency.txt``.
c. The day pick counts only the trips of the routes the run measures.
"""

from __future__ import annotations

import io
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from ghsci.loaders.builtins._gtfs_days import RouteFilter, service_profile
from ghsci.loaders.builtins.gtfs import GtfsNoStopsInArea
from ghsci.loaders.taxonomies.gtfs_vocab import base_route_type
from tests.unit.test_gtfs_legacy_corrected import (
    _feed,
    _line,
    _loader_records,
    _zipped,
)

pytestmark = pytest.mark.unit

STARTS = [7 * 60 + 10 * k for k in range(10)]


def _bus_and_extended_tram(tmp_path: Path) -> Path:
    """Route B (type 3) through S1-S3 and route X (type 900, a tram in the
    extended table) through T1-T3, every 10 minutes."""
    bus_trips, bus_times = _line("b", ["S1", "S2", "S3"], STARTS, route="B")
    tram_trips, tram_times = _line("x", ["T1", "T2", "T3"], STARTS, route="X")
    feed = _feed(
        bus_trips + tram_trips,
        bus_times + tram_times,
        route_types={"B": 3, "X": 900},
    )
    return _zipped(feed, tmp_path / "f.zip")


def test_the_extended_table_reads_by_hundreds() -> None:
    assert [base_route_type(t) for t in (3, 100, 109, 204, 401, 700, 800, 900)] == [
        3,
        2,
        2,
        3,
        1,
        3,
        11,
        0,
    ]
    assert [base_route_type(t) for t in (1000, 1200, 1300, 1400)] == [4, 4, 6, 7]
    # Google's table: 300 suburban railway, 400-404 urban railway (metro,
    # underground), 405 monorail, 500 metro, 600 underground.
    assert [base_route_type(t) for t in (300, 400, 402, 403, 404)] == [2, 1, 1, 1, 1]
    assert [base_route_type(t) for t in (405, 500, 600)] == [12, 1, 1]
    assert base_route_type(1100) is None  # air: no mode of ours
    assert base_route_type(1700) is None


def test_legacy_leaves_extended_types_out_and_says_how_many(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = _bus_and_extended_tram(tmp_path)
    with caplog.at_level("WARNING"):
        stops = _loader_records(path, "legacy")
    assert set(stops) == {"S1", "S2", "S3"}
    assert "routes of an extended route type (100-1700) not counted: 1" in caplog.text


def test_v1_counts_an_extended_type_as_its_base_mode(tmp_path: Path) -> None:
    path = _bus_and_extended_tram(tmp_path)
    as_is = _loader_records(path, "gtfs_kit", route_types=[0])
    assert set(as_is) == set()
    base = _loader_records(
        path, "gtfs_kit", route_types=[0], extended_route_types="base_mode"
    )
    assert set(base) == {"T1", "T2", "T3"}
    # No filter: every route, as before, in both readings.
    assert set(_loader_records(path, "gtfs_kit")) == {
        "S1",
        "S2",
        "S3",
        "T1",
        "T2",
        "T3",
    }


def _rewrite(path: Path, **tables: pd.DataFrame) -> Path:
    """``path`` with members replaced (``routes=...``, ``agency=...``)."""
    with zipfile.ZipFile(path) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    for name, table in tables.items():
        members[f"{name}.txt"] = table.to_csv(index=False).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    path.write_bytes(buffer.getvalue())
    return path


def _routes_without_agency(path: Path) -> pd.DataFrame:
    with zipfile.ZipFile(path) as zf:
        routes = pd.read_csv(zf.open("routes.txt"), dtype=str)
    return routes.drop(columns="agency_id")


def test_an_agency_filter_on_a_one_agency_feed_reads_agency_txt(
    tmp_path: Path,
) -> None:
    path = _bus_and_extended_tram(tmp_path)
    _rewrite(path, routes=_routes_without_agency(path))
    assert set(_loader_records(path, "gtfs_kit", agency_ids=["A"])) == {
        "S1",
        "S2",
        "S3",
        "T1",
        "T2",
        "T3",
    }
    assert _loader_records(path, "gtfs_kit", agency_ids=["OTHER"]) == {}


def test_an_agency_filter_that_cannot_be_applied_is_refused(tmp_path: Path) -> None:
    path = _bus_and_extended_tram(tmp_path)
    two = pd.DataFrame(
        {
            "agency_id": ["A", "B"],
            "agency_name": ["A", "B"],
            "agency_url": ["http://a", "http://b"],
            "agency_timezone": ["Atlantic/Canary"] * 2,
        }
    )
    _rewrite(path, routes=_routes_without_agency(path), agency=two)
    with pytest.raises(GtfsNoStopsInArea, match="operator"):
        _loader_records(path, "gtfs_kit", agency_ids=["A"])


def _profile(path: Path, routes: RouteFilter) -> dict[date, int]:
    with zipfile.ZipFile(path) as zf:
        return service_profile(zf, routes=routes)


def test_the_day_profile_counts_only_the_routes_measured(tmp_path: Path) -> None:
    """Ten bus and ten tram trips a weekday: a tram-only run's days are judged on
    the ten tram trips, and legacy's ten modes leave the extended tram out."""
    path = _bus_and_extended_tram(tmp_path)
    monday = date(2025, 5, 5)
    assert _profile(path, RouteFilter())[monday] == 20
    tram = RouteFilter(route_types=frozenset({0}), base_mode=True)
    assert _profile(path, tram)[monday] == 10
    legacy = RouteFilter.of(
        route_types=None,
        agency_ids=None,
        headway_model="legacy",
        extended_route_types="as_is",
    )
    assert _profile(path, legacy)[monday] == 10
    assert _profile(path, RouteFilter(agency_ids=frozenset({"OTHER"}))) == {}
