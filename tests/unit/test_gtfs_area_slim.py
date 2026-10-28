"""Tier 1 — cutting a feed to its study area changes no stop's numbers.

The loader reads only the trips that call inside the study area
(``_gtfs_slim.area_slim_zip``). Every per-stop value must be exactly what the
whole feed gives: this is the parity-bound loader, and ``legacy_v4_16`` must
reproduce legacy GHSCI to the last bit. Each case computes the records twice,
once from the whole feed and once from the cut, and compares every field.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import shapely.geometry as sg
from shapely.geometry import shape

from ghsci.bundled_data import (
    LAS_PALMAS_GTFS_ZIP,
    LAS_PALMAS_REGION_GEOJSON,
    bundled_data_locator,
    resolve_source_locator,
)
from ghsci.loaders.builtins import _gtfs_slim
from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams

pytestmark = pytest.mark.unit

FEED = Path(resolve_source_locator(bundled_data_locator(LAS_PALMAS_GTFS_ZIP)))
REGION = shape(
    json.loads(
        Path(
            resolve_source_locator(bundled_data_locator(LAS_PALMAS_REGION_GEOJSON))
        ).read_text()
    )["features"][0]["geometry"]
)
# A few blocks of the old town: most of the feed's trips never call here.
SMALL = sg.box(-15.425, 28.095, -15.405, 28.112)
LEGACY_WINDOW = {"start": "07:00:00", "end": "19:00:00"}


def _records(
    monkeypatch: pytest.MonkeyPatch, path: Path, area: Any, *, cut: bool, **params: Any
) -> list[dict[str, Any]]:
    if not cut:
        real = _gtfs_slim.area_slim_zip

        def whole(src: Path, polygon: Any, dest: Path) -> tuple[Path, frozenset[str]]:
            return src, real(src, polygon, dest)[1]

        monkeypatch.setattr(_gtfs_slim, "area_slim_zip", whole)
    try:
        loader_params = GtfsLoaderParams(
            feature_type_id=str(uuid4()), feed_paths=[str(path)], **params
        )
        records = list(
            GtfsLoader()._compute_one_feed(
                feed_path=path, params=loader_params, region_polygon=area
            )
        )
    finally:
        monkeypatch.undo()
    return [{**vars(r), "geometry": r.geometry.wkb} for r in records]


CASES = {
    "legacy, the parity window": dict(
        headway_model="legacy",
        representative_date="20230419",
        date_range=("20230405", "20230605"),
        time_window=LEGACY_WINDOW,
        interpolate_stop_times=True,
    ),
    "gtfs_kit, one day": dict(
        representative_date="20230419", time_window="weekday_am_peak"
    ),
    "gtfs_kit, a date range": dict(
        representative_date="20230419",
        date_range=("20230405", "20230505"),
        time_window=LEGACY_WINDOW,
    ),
}


@pytest.mark.parametrize("area", [REGION, SMALL], ids=["study area", "small area"])
@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.pipeline
def test_the_cut_feed_gives_every_stop_the_same_record(
    monkeypatch: pytest.MonkeyPatch, case: str, area: Any
) -> None:
    whole = _records(monkeypatch, FEED, area, cut=False, **CASES[case])
    cut = _records(monkeypatch, FEED, area, cut=True, **CASES[case])
    assert whole, "the case must emit stops to compare"
    assert cut == whole


@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.pipeline
def test_a_feed_with_no_stop_in_the_area_serves_none(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    far = sg.box(12.0, 45.0, 12.1, 45.1)
    assert _records(monkeypatch, FEED, far, cut=False, **CASES[case]) == []
    assert _records(monkeypatch, FEED, far, cut=True, **CASES[case]) == []


def test_the_small_area_really_drops_trips(tmp_path: Path) -> None:
    slim, _ = _gtfs_slim.area_slim_zip(FEED, SMALL, tmp_path / "cut.zip")
    with zipfile.ZipFile(FEED) as a, zipfile.ZipFile(slim) as b:
        # Most lines cross the old town, so most trips stay (63 % measured).
        kept = b.read("stop_times.txt").count(b"\n")
        assert kept < 0.75 * a.read("stop_times.txt").count(b"\n")
        assert "shapes.txt" not in b.namelist()


def _feed_with_untimed_trip_outside(path: Path) -> None:
    """Two trips: T1 in the area with direction_id, T2 outside with none and an
    untimed middle stop. Whether gtfs-kit may split by direction, and whether
    the feed needed interpolation, are both decided over the WHOLE feed."""
    files = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\na,A,https://a.test,UTC\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_type\nR1,a,1,3\n",
        "stops.txt": (
            "stop_id,stop_name,stop_lat,stop_lon\n"
            "S1,In,45.000,12.500\nS2,In,45.001,12.500\n"
            "X1,Out,46.000,13.000\nX2,Out,46.001,13.000\nX3,Out,46.002,13.000\n"
        ),
        "trips.txt": "route_id,service_id,trip_id,direction_id\nR1,W,T1,0\nR1,W,T2,\n",
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "T1,07:00:00,07:00:00,S1,1\nT1,07:05:00,07:05:00,S2,2\n"
            "T2,08:00:00,08:00:00,X1,1\nT2,,,X2,2\nT2,08:10:00,08:10:00,X3,3\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\nW,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)


def test_feed_wide_decisions_ignore_the_cut(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "two_trips.zip"
    _feed_with_untimed_trip_outside(path)
    area = sg.box(12.49, 44.99, 12.51, 45.01)
    params = dict(
        representative_date="20240117",
        time_window="weekday_am_peak",
        interpolate_stop_times=True,
    )
    whole = _records(monkeypatch, path, area, cut=False, **params)
    cut = _records(monkeypatch, path, area, cut=True, **params)
    assert cut == whole
    assert all(r["interpolated"] for r in cut)  # T2, outside, had an untimed stop
    assert all(r["split_directions"] is False for r in cut)  # T2 has no direction


def test_feature_ids_follow_the_content_not_the_file_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    a, b = tmp_path / "staged_a1.zip", tmp_path / "staged_b2.zip"
    a.write_bytes(FEED.read_bytes())
    b.write_bytes(FEED.read_bytes())
    params = CASES["gtfs_kit, one day"]
    ids_a = {
        r["namespaced_stop_id"]
        for r in _records(monkeypatch, a, SMALL, cut=True, **params)
    }
    ids_b = {
        r["namespaced_stop_id"]
        for r in _records(monkeypatch, b, SMALL, cut=True, **params)
    }
    assert ids_a == ids_b


def _frequency_feed(path: Path) -> Path:
    """One template trip, every 10 min from 07:00 to 08:00, on weekdays."""
    files = {
        "agency.txt": "agency_id,agency_name,agency_url,agency_timezone\na,A,https://a.test,UTC\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_type\nR1,a,1,3\n",
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\nS1,A,45.000,12.500\nS2,B,45.001,12.500\n",
        "trips.txt": "route_id,service_id,trip_id,direction_id\nR1,W,T,0\n",
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "T,07:00:00,07:00:00,S1,1\nT,07:05:00,07:05:00,S2,2\n"
        ),
        "frequencies.txt": "trip_id,start_time,end_time,headway_secs\nT,07:00:00,08:00:00,600\n",
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
            "start_date,end_date\nW,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
    }
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def test_a_frequency_based_trip_counts_every_departure_under_gtfs_kit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One template trip every 10 min from 07:00 to 08:00 is six departures.
    gtfs-kit alone counted it once and gave the stop no headway."""
    path = _frequency_feed(tmp_path / "frequencies.zip")
    (s1, _s2) = sorted(
        _records(
            monkeypatch,
            path,
            sg.box(12.49, 44.99, 12.51, 45.01),
            cut=True,
            representative_date="20240117",
            time_window="weekday_am_peak",
        ),
        key=lambda r: r["raw_stop_id"],
    )
    assert s1["num_trips"] == 6
    assert s1["headway_min"] == pytest.approx(10.0)


@pytest.mark.parametrize("model", ["legacy", "legacy_corrected"])
def test_legacys_counters_keep_their_own_frequency_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: str
) -> None:
    """Legacy's counter reads ``frequencies.txt`` itself (``headway_secs``, here
    10 min); expanding the template first would count six departures over the
    three-hour window instead (30 min)."""
    (s1, _s2) = sorted(
        _records(
            monkeypatch,
            _frequency_feed(tmp_path / "frequencies.zip"),
            sg.box(12.49, 44.99, 12.51, 45.01),
            cut=True,
            headway_model=model,
            representative_date="20240117",
            time_window="weekday_am_peak",
        ),
        key=lambda r: r["raw_stop_id"],
    )
    assert s1["headway_min"] == pytest.approx(10.0)


def _spaced_headers(src: Path, dest: Path) -> Path:
    """The same feed with a space after every comma of every header line (as some
    publishers write them). GTFS asks for none; the validator warns and strips."""
    with (
        zipfile.ZipFile(src) as a,
        zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as b,
    ):
        for info in a.infolist():
            data = a.read(info)
            if info.filename.endswith(".txt"):
                head, _, rest = data.partition(b"\n")
                data = head.replace(b",", b", ") + b"\n" + rest
            b.writestr(info.filename, data)
    return dest


@pytest.mark.pipeline
def test_header_names_with_spaces_are_read_as_gtfs_kit_reads_them(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Review item 10: the area cut, the day profile and the row check read
    'stop_id, stop_lat' as 'stop_id', 'stop_lat' (gtfs-kit strips them itself)."""
    from ghsci.loaders.builtins._gtfs_check import _facts
    from ghsci.loaders.builtins._gtfs_days import service_profile

    spaced = _spaced_headers(FEED, tmp_path / "spaced.zip")
    params = CASES["legacy, the parity window"]

    def stops(path: Path) -> list[dict[str, Any]]:
        # The feed id is the file's hash, so it differs; every other field must not.
        return [
            {k: v for k, v in r.items() if k not in ("feed_id", "namespaced_stop_id")}
            for r in _records(monkeypatch, path, SMALL, cut=True, **params)
        ]

    assert stops(spaced) == stops(FEED)
    with zipfile.ZipFile(FEED) as a, zipfile.ZipFile(spaced) as b:
        assert service_profile(b) == service_profile(a)
        facts = [_facts(z, REGION, deadline=None) for z in (b, a)]
        for f in facts:
            f.pop("stops_crc")  # the CRC of stops.txt's bytes, which differ
        assert facts[0] == facts[1]


@pytest.mark.pipeline
def test_the_same_feed_twice_is_read_once(tmp_path: Path) -> None:
    """Review item 11: an upload also added from the catalogue (or two catalogue
    ids serving the same bytes) gave every stop twice, and the write refused the
    whole layer after the full computation."""
    import shutil

    copy = tmp_path / "copy.zip"
    shutil.copyfile(FEED, copy)
    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(FEED), str(copy)],
        **CASES["legacy, the parity window"],
    )
    both = list(GtfsLoader()._load_and_compute(params, SMALL))
    once = list(
        GtfsLoader()._load_and_compute(
            params.model_copy(update={"feed_paths": [str(FEED)]}), SMALL
        )
    )
    assert len(both) == len(once) > 0
    assert len({r.namespaced_stop_id for r in both}) == len(both)


def test_the_same_feed_twice_with_different_days_is_refused(tmp_path: Path) -> None:
    import shutil

    from ghsci.loaders.builtins._gtfs_days import FeedDates

    copy = tmp_path / "copy.zip"
    shutil.copyfile(FEED, copy)
    params = GtfsLoaderParams(
        feature_type_id=str(uuid4()),
        feed_paths=[str(FEED), str(copy)],
        feed_dates={str(copy): FeedDates(representative_date="20230503")},
        **CASES["legacy, the parity window"],
    )
    with pytest.raises(ValueError, match="twice"):
        list(GtfsLoader()._load_and_compute(params, SMALL))
