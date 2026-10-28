"""Tier 1 — one feed's facts for a study area, read without downloading it.

The bundled Las Palmas feed is served by a mock server that answers HTTP
``Range`` requests, as the Mobility Database host does. Every fact is checked
against an independent full read of the same zip.
"""

from __future__ import annotations

import csv
import io
import json
import time
import zipfile
from pathlib import Path

import httpx
import pytest
import shapely
from shapely.geometry import shape

from ghsci.bundled_data import (
    LAS_PALMAS_GTFS_ZIP,
    LAS_PALMAS_REGION_GEOJSON,
    bundled_data_locator,
    resolve_source_locator,
)
from ghsci.loaders import _download
from ghsci.loaders.builtins import _gtfs_check
from ghsci.loaders.builtins._gtfs_check import quick_check

pytestmark = pytest.mark.unit

FEED = Path(resolve_source_locator(bundled_data_locator(LAS_PALMAS_GTFS_ZIP)))
BLOB = FEED.read_bytes()
AREA = shape(
    json.loads(
        Path(
            resolve_source_locator(bundled_data_locator(LAS_PALMAS_REGION_GEOJSON))
        ).read_text()
    )["features"][0]["geometry"]
)
HOSTED = "https://files.mobilitydatabase.org/"
MODIFIED = "Fri, 18 Sep 2026 00:29:28 GMT"


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_download, "_resolve", lambda host: ["93.184.216.34"])


def _server(
    blob: bytes, seen: list[str], *, dataset_etag: str = '"v1"'
) -> httpx.MockTransport:
    """``latest.zip`` and its dataset copy, both answering ranges."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(path)
        start, end = (
            int(x) for x in request.headers["range"].removeprefix("bytes=").split("-")
        )
        end = min(end, len(blob) - 1)
        etag = dataset_etag if not path.endswith("/latest.zip") else '"v1"'
        return httpx.Response(
            206,
            content=blob[start : end + 1],
            headers={
                "Content-Range": f"bytes {start}-{end}/{len(blob)}",
                "ETag": etag,
                "Last-Modified": MODIFIED,
            },
        )

    return httpx.MockTransport(handler)


def _expected() -> tuple[int, set[int], int]:
    with zipfile.ZipFile(io.BytesIO(BLOB)) as zf:
        stops = list(
            csv.DictReader(io.TextIOWrapper(zf.open("stops.txt"), "utf-8-sig"))
        )
        routes = list(
            csv.DictReader(io.TextIOWrapper(zf.open("routes.txt"), "utf-8-sig"))
        )
        crc = zf.getinfo("stops.txt").CRC
    inside = sum(
        1
        for s in stops
        if (s.get("location_type") or "0") in ("", "0")
        and shapely.contains_xy(AREA, float(s["stop_lon"]), float(s["stop_lat"]))
    )
    return inside, {int(r["route_type"]) for r in routes}, crc


def test_the_facts_match_a_full_read_of_the_same_zip() -> None:
    seen: list[str] = []
    result = quick_check(
        f"{HOSTED}tld-767/latest.zip",
        AREA,
        feed_id="tld-767",
        transport=_server(BLOB, seen),
    )
    inside, modes, crc = _expected()
    assert inside > 0
    assert result.stops_in_area == inside
    assert result.modes == sorted(modes)
    assert result.stops_crc == crc
    assert result.size_bytes == len(BLOB)
    assert result.service is not None and result.service.start <= result.service.end
    assert result.version == '"v1"'
    # Fewer than the map's cap, so every stop inside is drawn.
    assert result.stops is not None and len(result.stops["features"]) == inside


def test_the_dataset_is_pinned_only_when_its_copy_answers_with_the_same_etag() -> None:
    url = f"{HOSTED}tld-767/latest.zip"
    same = quick_check(url, AREA, feed_id="tld-767", transport=_server(BLOB, []))
    assert same.dataset_id == "tld-767-202609180029"
    other = quick_check(
        url, AREA, feed_id="tld-767", transport=_server(BLOB, [], dataset_etag='"v0"')
    )
    assert other.dataset_id is None


def test_a_member_too_large_to_read_leaves_its_fact_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_gtfs_check, "_MAX_MEMBER_BYTES", 10)
    result = quick_check(f"{HOSTED}x/latest.zip", AREA, transport=_server(BLOB, []))
    assert result.stops_in_area is None and result.stops is None
    assert result.modes is None and result.service is None
    assert result.stops_crc is not None  # the zip directory is still read


# --- The full check, on the downloaded file ----------------------------------------


@pytest.mark.pipeline
def test_the_full_check_counts_the_stops_the_run_will_measure() -> None:
    import hashlib

    from ghsci.loaders.builtins._gtfs_check import full_check
    from ghsci.loaders.builtins.gtfs import GtfsLoader, GtfsLoaderParams

    params = GtfsLoaderParams(
        feature_type_id="check",
        feed_paths=[str(FEED)],
        headway_model="legacy",
        representative_date="20230419",
        date_range=("20230405", "20230605"),
        time_window={"start": "07:00:00", "end": "19:00:00"},
    )
    result = full_check(FEED, AREA, params, dataset_id=None)
    run = list(
        GtfsLoader()._compute_one_feed(
            feed_path=FEED, params=params, region_polygon=AREA
        )
    )
    assert result.served_stops_in_area == len(run) > 0
    assert result.stops_in_area is not None
    assert result.served_stops_in_area <= result.stops_in_area
    assert result.sha256 == hashlib.sha256(BLOB).hexdigest()
    assert (result.representative_date, result.date_range) == (
        "20230419",
        ("20230405", "20230605"),
    )


def test_a_feed_without_days_serves_no_stop() -> None:
    from ghsci.loaders.builtins._gtfs_check import full_check

    result = full_check(FEED, AREA, None, dataset_id=None)
    assert result.served_stops_in_area == 0
    assert result.stops_in_area


def test_a_member_still_being_read_at_the_deadline_gives_nulls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deadline is checked as rows stream, so one slow member cannot run past
    it: the facts it holds, and those after it, are null instead."""
    from ghsci.loaders.builtins._gtfs_check import _facts

    big = io.BytesIO()
    with zipfile.ZipFile(big, "w") as zf:
        zf.writestr(
            "stops.txt",
            "stop_id,stop_lat,stop_lon\n"
            + "".join(f"s{i},28.1,-15.42\n" for i in range(5000)),
        )
        zf.writestr("routes.txt", "route_id,route_type\nR,3\n")
    clock = iter([0.0, 0.0, 0.0] + [1000.0] * 10_000)
    monkeypatch.setattr(_gtfs_check.time, "monotonic", lambda: next(clock))
    with zipfile.ZipFile(big) as zf:
        facts = _facts(zf, AREA, deadline=10.0)
    assert facts["stops_in_area"] is None
    assert facts["modes"] is None
    assert facts["stops_crc"] is not None  # read free from the zip directory


def test_with_time_left_every_fact_is_read() -> None:
    from ghsci.loaders.builtins._gtfs_check import _facts

    with zipfile.ZipFile(FEED) as zf:
        facts = _facts(zf, AREA, deadline=time.monotonic() + 60)
    assert facts["stops_in_area"] and facts["modes"] and facts["service"]


def _serving(blob: bytes, headers: dict[str, str] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        start, end = (
            int(x) for x in request.headers["range"].removeprefix("bytes=").split("-")
        )
        end = min(end, len(blob) - 1)
        return httpx.Response(
            206,
            content=blob[start : end + 1],
            headers={
                "Content-Range": f"bytes {start}-{end}/{len(blob)}",
                **(headers or {}),
            },
        )

    return httpx.MockTransport(handler)


def test_a_zip_bomb_is_refused_by_the_quick_check() -> None:
    """The same zip check every reader makes: a stops.txt that unpacks 600:1."""
    from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedRefused

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "stops.txt", "stop_id,stop_lat,stop_lon\n" + "s,45.0,7.0\n" * 200_000
        )
    with pytest.raises(GtfsFeedRefused):
        quick_check(
            "https://feeds.example/f.zip", AREA, transport=_serving(buffer.getvalue())
        )


def test_a_malformed_last_modified_leaves_the_dataset_unconfirmed() -> None:
    """The header is the server's: a date it cannot be, or one past 9999 with an
    offset, only leaves the copy unpinned; the facts stand."""
    for modified in ("not a date", "Fri, 31 Dec 9999 23:59:59 -2359"):
        result = quick_check(
            f"{HOSTED}mdb-1/latest.zip",
            AREA,
            feed_id="mdb-1",
            transport=_serving(BLOB, {"ETag": '"v1"', "Last-Modified": modified}),
        )
        assert result.dataset_id is None
        assert result.stops_in_area
