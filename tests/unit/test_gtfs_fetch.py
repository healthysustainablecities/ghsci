"""Tier 2 — GTFS feed discovery + download (``loaders.builtins._gtfs_fetch``)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import httpx
import pytest

from ghsci.loaders.builtins._gtfs_fetch import (
    _MOBILITYDB_CSV_TTL_S,
    GtfsApiKeyMissing,
    GtfsFetchSpec,
    discover_feeds,
    fetch_feed,
)

pytestmark = pytest.mark.unit

_CSV_HEADER = (
    "id,data_type,status,name,provider,location.municipality,"
    "location.subdivision_name,location.country_code,urls.latest,"
    "urls.direct_download,urls.license,"
    "location.bounding_box.minimum_latitude,"
    "location.bounding_box.maximum_latitude,"
    "location.bounding_box.minimum_longitude,"
    "location.bounding_box.maximum_longitude"
)
# Row 1 covers London (intersects the query bbox); row 2 covers Japan (does not);
# row 3 is inactive and must be skipped.
_CSV = "\n".join(
    [
        _CSV_HEADER,
        "tfl,gtfs,active,TfL,Transport for London,London,England,GB,"
        "https://x/tfl/latest.zip,https://tfl/direct.zip,CC-BY-4.0,"
        "51.3,51.7,-0.5,0.3",
        "jp,gtfs,active,Agematsu,Agematsu,Agematsu,Nagano,JP,"
        "https://x/jp/latest.zip,,CC0-1.0,35.7,35.9,137.6,137.8",
        "old,gtfs,inactive,Old Feed,Old,X,X,GB,https://x/old.zip,,,51.3,51.7,-0.5,0.3",
    ]
)

_QUERY_BBOX = (-0.5, 51.4, 0.1, 51.6)  # w, s, e, n


def _csv_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_CSV)

    return httpx.MockTransport(handler)


def test_discover_mobilitydb_filters_by_bbox_and_status() -> None:
    feeds = discover_feeds(_QUERY_BBOX, "mobilitydatabase", transport=_csv_transport())
    ids = {f.id for f in feeds}
    assert ids == {"tfl"}  # JP is out of bbox, old is inactive
    tfl = feeds[0]
    assert tfl.provider == "mobilitydatabase"
    assert tfl.name == "TfL"
    assert tfl.download_url == "https://x/tfl/latest.zip"  # prefers urls.latest
    assert tfl.license == "CC-BY-4.0"
    assert tfl.bbox == (-0.5, 51.3, 0.3, 51.7)


def test_discover_transitland_requires_key() -> None:
    with pytest.raises(GtfsApiKeyMissing):
        discover_feeds(_QUERY_BBOX, "transitland", transport=_csv_transport())


def test_discover_transitland_normalises_feeds() -> None:
    body = (
        '{"feeds":[{"onestop_id":"f-gcpv-caltrain","name":"Caltrain",'
        '"operators":[{"name":"Caltrain"}],'
        '"license":{"spdx_identifier":"CC0-1.0"}}]}'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        # The credential rides the HEADER, never the URL: URLs land verbatim
        # in exception text, logs and cache manifests.
        assert "apikey" not in str(request.url)
        assert request.headers.get("apikey") == "secret"
        return httpx.Response(200, text=body)

    feeds = discover_feeds(
        _QUERY_BBOX,
        "transitland",
        api_key="secret",
        transport=httpx.MockTransport(handler),
    )
    assert len(feeds) == 1
    assert feeds[0].id == "f-gcpv-caltrain"
    assert feeds[0].operator == "Caltrain"
    assert feeds[0].license == "CC0-1.0"


def test_fetch_feed_mobilitydb_downloads_zip(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://x/tfl/latest.zip"
        return httpx.Response(200, content=b"PK\x03\x04zip")

    spec = GtfsFetchSpec(
        provider="mobilitydatabase",
        feed_id="tfl",
        download_url="https://x/tfl/latest.zip",
    )
    path = fetch_feed(spec, tmp_path, transport=httpx.MockTransport(handler))
    assert path.exists()
    assert path.read_bytes() == b"PK\x03\x04zip"
    assert path.suffix == ".zip"


def test_fetch_feed_concurrent_callers_download_once(tmp_path: Path) -> None:
    """The source-prefetch thread and the loader may fetch the same feed at
    the same time; single_flight must collapse them to one HTTP request."""
    import threading

    request_count = 0
    first_request_started = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        first_request_started.set()
        return httpx.Response(200, content=b"PK\x03\x04zip")

    spec = GtfsFetchSpec(
        provider="mobilitydatabase",
        feed_id="tfl",
        download_url="https://x/tfl/latest.zip",
    )
    transport = httpx.MockTransport(handler)
    results: list[Path] = []

    def fetch() -> None:
        results.append(fetch_feed(spec, tmp_path, transport=transport))

    threads = [threading.Thread(target=fetch) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert request_count == 1
    assert len(results) == 2
    assert results[0] == results[1]
    assert results[0].read_bytes() == b"PK\x03\x04zip"


def test_fetch_feed_transitland_requires_key(tmp_path: Path) -> None:
    spec = GtfsFetchSpec(provider="transitland", feed_id="f-x")
    with pytest.raises(GtfsApiKeyMissing):
        fetch_feed(spec, tmp_path)


def _counting_csv_transport(counter: list[int]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        counter.append(1)
        return httpx.Response(200, text=_CSV)

    return httpx.MockTransport(handler)


def test_mobilitydb_csv_cache_is_reused_within_its_ttl(tmp_path: Path) -> None:
    calls: list[int] = []
    transport = _counting_csv_transport(calls)
    for _ in range(3):
        discover_feeds(
            (-0.5, 51.3, 0.3, 51.7),
            "mobilitydatabase",
            cache_dir=tmp_path,
            transport=transport,
        )
    assert len(calls) == 1
    assert (tmp_path / "mobilitydb_feeds_v2.csv").exists()


def test_mobilitydb_csv_cache_refreshes_once_stale(tmp_path: Path) -> None:
    """The cache used to be keyed on existence alone, so the first search a
    deployment ran pinned its catalogue forever — a feed added upstream stayed
    invisible until someone deleted the file by hand."""
    calls: list[int] = []
    transport = _counting_csv_transport(calls)
    bbox = (-0.5, 51.3, 0.3, 51.7)
    discover_feeds(bbox, "mobilitydatabase", cache_dir=tmp_path, transport=transport)
    assert len(calls) == 1

    cached = tmp_path / "mobilitydb_feeds_v2.csv"
    stale = time.time() - _MOBILITYDB_CSV_TTL_S - 1
    os.utime(cached, (stale, stale))

    discover_feeds(bbox, "mobilitydatabase", cache_dir=tmp_path, transport=transport)
    assert len(calls) == 2


def test_mobilitydb_csv_falls_back_to_a_stale_copy_when_upstream_is_down(
    tmp_path: Path,
) -> None:
    """Serving yesterday's catalogue beats failing the search outright."""
    calls: list[int] = []
    discover_feeds(
        (-0.5, 51.3, 0.3, 51.7),
        "mobilitydatabase",
        cache_dir=tmp_path,
        transport=_counting_csv_transport(calls),
    )
    cached = tmp_path / "mobilitydb_feeds_v2.csv"
    stale = time.time() - _MOBILITYDB_CSV_TTL_S - 1
    os.utime(cached, (stale, stale))

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    feeds = discover_feeds(
        (-0.5, 51.3, 0.3, 51.7),
        "mobilitydatabase",
        cache_dir=tmp_path,
        transport=httpx.MockTransport(failing),
    )
    assert [f.id for f in feeds] == ["tfl"]


def test_mobilitydb_csv_raises_when_upstream_is_down_and_nothing_is_cached(
    tmp_path: Path,
) -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(RuntimeError):
        discover_feeds(
            (-0.5, 51.3, 0.3, 51.7),
            "mobilitydatabase",
            cache_dir=tmp_path,
            transport=httpx.MockTransport(failing),
        )
