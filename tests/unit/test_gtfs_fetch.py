"""Tier 2 — GTFS feed discovery + download (``loaders.builtins._gtfs_fetch``)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import pytest
from pydantic import ValidationError

from ghsci.bundled_data import (
    LAS_PALMAS_GTFS_ZIP,
    bundled_data_locator,
    resolve_source_locator,
)
from ghsci.loaders import _download
from ghsci.loaders.builtins import _gtfs_fetch
from ghsci.loaders.builtins._gtfs_fetch import (
    _MOBILITYDB_CSV_TTL_S,
    _MOBILITYDB_FEEDS_CSV,
    GtfsApiKeyMissing,
    GtfsFeedRefused,
    GtfsFetchSpec,
    catalogue_rows,
    check_feed_zip,
    fetch_feed,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every GTFS fetch resolves its host and checks the address is public; here
    every name resolves to one public address, with no real DNS."""
    monkeypatch.setattr(_download, "_resolve", lambda host: ["93.184.216.34"])


def _url(request: httpx.Request) -> str:
    """The URL the fetcher was asked for: requests go to the checked address,
    with the name in the Host header."""
    return str(request.url.copy_with(host=request.headers["host"]))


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


def _feed_transport(
    seen: list[httpx.Request] | None = None, body: bytes = b"PK\x03\x04zip"
) -> httpx.MockTransport:
    """The catalogue CSV at its own URL; every other URL answers with ``body``."""

    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if _url(request) == _MOBILITYDB_FEEDS_CSV:
            return httpx.Response(200, text=_CSV)
        return httpx.Response(200, content=body)

    return httpx.MockTransport(handler)


def test_fetch_feed_mobilitydb_downloads_the_catalogue_url(tmp_path: Path) -> None:
    """The URL comes from the server's catalogue, never from the request. A config
    saved by an older selector still carries one; it must not be fetched."""
    seen: list[httpx.Request] = []
    spec = GtfsFetchSpec.model_validate(
        {
            "provider": "mobilitydatabase",
            "feed_id": "tfl",
            "download_url": "http://169.254.169.254/latest/meta-data/",
        }
    )
    path = fetch_feed(spec, tmp_path, transport=_feed_transport(seen))
    assert path.read_bytes() == b"PK\x03\x04zip"
    assert path.suffix == ".zip"
    assert [_url(r) for r in seen] == [
        _MOBILITYDB_FEEDS_CSV,
        "https://x/tfl/latest.zip",
    ]


def test_fetch_feed_refuses_a_feed_the_catalogue_does_not_list(tmp_path: Path) -> None:
    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="mdb-404")
    with pytest.raises(ValueError, match="no feed 'mdb-404'"):
        fetch_feed(spec, tmp_path, transport=_feed_transport())


@pytest.mark.parametrize("feed_id", ["../../me", "f-x/../../me", "", ".hidden"])
def test_a_feed_id_cannot_change_the_download_path(feed_id: str) -> None:
    with pytest.raises(ValidationError):
        GtfsFetchSpec(provider="transitland", feed_id=feed_id)


def test_the_api_key_goes_to_transitland_only(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="tfl")
    fetch_feed(spec, tmp_path, api_key="secret", transport=_feed_transport(seen))
    assert seen and all("apikey" not in r.headers for r in seen)


def test_the_transitland_key_does_not_follow_a_redirect_to_another_host(
    tmp_path: Path,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.headers["host"] == "api.transit.land":
            return httpx.Response(
                302, headers={"location": "https://storage.example/feed.zip"}
            )
        return httpx.Response(200, content=b"PK\x03\x04zip")

    spec = GtfsFetchSpec(provider="transitland", feed_id="f-x")
    fetch_feed(spec, tmp_path, api_key="secret", transport=httpx.MockTransport(handler))
    assert [(r.headers["host"], r.headers.get("apikey")) for r in seen] == [
        ("api.transit.land", "secret"),
        ("storage.example", None),
    ]


@pytest.mark.parametrize("declared", [True, False])
def test_a_download_over_the_cap_lands_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared: bool
) -> None:
    """Refused up front when the size is declared, and while streaming when it is
    not (Content-Length can be absent or wrong)."""
    monkeypatch.setattr(_gtfs_fetch, "_MAX_FEED_DOWNLOAD_BYTES", 10)

    def handler(request: httpx.Request) -> httpx.Response:
        if _url(request) == _MOBILITYDB_FEEDS_CSV:
            return httpx.Response(200, text=_CSV)
        if declared:  # refused on the header alone, before any body arrives
            return httpx.Response(
                200, headers={"Content-Length": "11"}, stream=httpx.ByteStream(b"x")
            )
        return httpx.Response(200, stream=httpx.ByteStream(b"x" * 11))

    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="tfl")
    with pytest.raises(_download.DownloadTooLarge):
        fetch_feed(spec, tmp_path, transport=httpx.MockTransport(handler))
    assert not list(tmp_path.rglob("*.zip"))


def test_check_feed_zip_refuses_a_zip_bomb(tmp_path: Path) -> None:
    bomb = tmp_path / "bomb.zip"
    with ZipFile(bomb, "w", ZIP_DEFLATED) as zf:
        zf.writestr("stop_times.txt", b"0" * 4 * 2**20)
    with pytest.raises(GtfsFeedRefused, match="expands more than"):
        check_feed_zip(bomb)


def test_check_feed_zip_refuses_more_than_the_largest_real_feed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_gtfs_fetch, "_MAX_FEED_UNZIPPED_BYTES", 100)
    feed = tmp_path / "feed.zip"
    with ZipFile(feed, "w") as zf:
        zf.writestr("stops.txt", "x" * 101)
    with pytest.raises(GtfsFeedRefused, match="unpacks to more than"):
        check_feed_zip(feed)


def test_check_feed_zip_accepts_a_real_feed() -> None:
    check_feed_zip(resolve_source_locator(bundled_data_locator(LAS_PALMAS_GTFS_ZIP)))


def test_fetch_feed_concurrent_callers_download_once(tmp_path: Path) -> None:
    """The source-prefetch thread and the loader may fetch the same feed at
    the same time; single_flight must collapse them to one HTTP request."""
    import threading

    request_count = 0
    first_request_started = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        if _url(request) == _MOBILITYDB_FEEDS_CSV:
            return httpx.Response(200, text=_CSV)
        request_count += 1
        first_request_started.set()
        return httpx.Response(200, content=b"PK\x03\x04zip")

    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="tfl")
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
        catalogue_rows(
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
    catalogue_rows(cache_dir=tmp_path, transport=transport)
    assert len(calls) == 1

    cached = tmp_path / "mobilitydb_feeds_v2.csv"
    stale = time.time() - _MOBILITYDB_CSV_TTL_S - 1
    os.utime(cached, (stale, stale))

    catalogue_rows(cache_dir=tmp_path, transport=transport)
    assert len(calls) == 2


def test_mobilitydb_csv_falls_back_to_a_stale_copy_when_upstream_is_down(
    tmp_path: Path,
) -> None:
    """Serving yesterday's catalogue beats failing the search outright."""
    calls: list[int] = []
    catalogue_rows(
        cache_dir=tmp_path,
        transport=_counting_csv_transport(calls),
    )
    cached = tmp_path / "mobilitydb_feeds_v2.csv"
    stale = time.time() - _MOBILITYDB_CSV_TTL_S - 1
    os.utime(cached, (stale, stale))

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    rows = catalogue_rows(cache_dir=tmp_path, transport=httpx.MockTransport(failing))
    assert "tfl" in {row["id"] for row in rows}


def test_mobilitydb_csv_raises_when_upstream_is_down_and_nothing_is_cached(
    tmp_path: Path,
) -> None:
    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(RuntimeError):
        catalogue_rows(
            cache_dir=tmp_path,
            transport=httpx.MockTransport(failing),
        )


def test_a_publisher_link_to_a_private_host_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalogue's ``urls.direct_download`` is the publisher's own server,
    so it goes through the public-only fetcher like every other GTFS request."""
    monkeypatch.setattr(
        _download,
        "_resolve",
        lambda host: ["10.0.0.5"] if host == "intranet.example" else ["93.184.216.34"],
    )
    catalogue = "\n".join(
        [
            _CSV_HEADER,
            "own,gtfs,active,Own,Own,X,X,GB,,https://intranet.example/f.zip,,",
        ]
    )
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(_url(request))
        return httpx.Response(200, text=catalogue)

    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="own")
    with pytest.raises(_download.PublicFetchRefused):
        fetch_feed(spec, tmp_path, transport=httpx.MockTransport(handler))
    assert seen == [_MOBILITYDB_FEEDS_CSV]


# --- A pinned copy ---------------------------------------------------------------

_BODY = b"PK\x03\x04zip"


def test_a_dataset_is_read_from_its_own_copy_without_the_catalogue(
    tmp_path: Path,
) -> None:
    import hashlib

    seen: list[httpx.Request] = []
    spec = GtfsFetchSpec(
        provider="mobilitydatabase", feed_id="tfl", dataset_id="tfl-202610120102"
    )
    path = fetch_feed(
        spec,
        tmp_path,
        transport=_feed_transport(seen),
        expected_sha256=hashlib.sha256(_BODY).hexdigest(),
    )
    assert path.read_bytes() == _BODY
    assert [_url(r) for r in seen] == [
        "https://files.mobilitydatabase.org/tfl/tfl-202610120102/tfl-202610120102.zip"
    ]


@pytest.mark.parametrize(
    "dataset_id", ["tfl-2026101201", "other-202610120102", "tfl-202610120102/../x"]
)
def test_a_dataset_must_be_a_copy_of_its_feed(dataset_id: str) -> None:
    with pytest.raises(ValidationError):
        GtfsFetchSpec(provider="mobilitydatabase", feed_id="tfl", dataset_id=dataset_id)


def test_a_configured_copy_with_days_of_its_own_is_named_by_its_spec() -> None:
    """A copy's days are keyed by its spec, which takes it; a ``pinned_for`` saved
    before the field went is ignored."""
    from ghsci.loaders.builtins._gtfs_days import days_of_entries

    year_copy = {
        "provider": "mobilitydatabase",
        "feed_id": "tfl",
        "dataset_id": "tfl-202301010000",
        "pinned_for": "study_year",
    }
    days = days_of_entries(
        [
            {"fetch": year_copy, "representative_date": "20230612"},
            {"fetch": {"provider": "mobilitydatabase", "feed_id": "mdb-1"}},
        ],
        2023,
    )
    assert days["feed_dates"] == {
        "fetch:mobilitydatabase:tfl:tfl-202301010000": {
            "representative_date": "20230612",
            "date_range": None,
        }
    }


def test_a_copy_that_is_not_the_pinned_one_is_refused_and_not_kept(
    tmp_path: Path,
) -> None:
    from ghsci.loaders.pins import SourcePinUnavailable

    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="tfl")
    with pytest.raises(SourcePinUnavailable) as caught:
        fetch_feed(
            spec, tmp_path, transport=_feed_transport(), expected_sha256="0" * 64
        )
    assert caught.value.dataset == "Transit timetable tfl"
    assert not list(tmp_path.rglob("*.zip"))


def test_a_cached_copy_is_checked_too(tmp_path: Path) -> None:
    import hashlib

    from ghsci.loaders.pins import SourcePinUnavailable

    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="tfl")
    fetch_feed(spec, tmp_path, transport=_feed_transport())
    # The same latest copy, cached: a pin on other bytes refuses it.
    with pytest.raises(SourcePinUnavailable):
        fetch_feed(
            spec,
            tmp_path,
            transport=_feed_transport(),
            expected_sha256=hashlib.sha256(b"x").hexdigest(),
        )
    pinned = hashlib.sha256(_BODY).hexdigest()
    assert (
        fetch_feed(
            spec, tmp_path, transport=_feed_transport(), expected_sha256=pinned
        ).read_bytes()
        == _BODY
    )


def test_another_projects_update_check_keeps_the_pinned_copy(tmp_path: Path) -> None:
    """Project A pins the latest copy; project B's update check fetches a newer
    one into the same slot. A's next run still reads its pinned bytes."""
    import hashlib

    catalog = tmp_path / "catalog.sqlite"
    spec = GtfsFetchSpec(provider="mobilitydatabase", feed_id="tfl")
    fetch_feed(
        spec,
        tmp_path / "c",
        transport=_feed_transport(body=b"PK-x"),
        cache_catalog_path=catalog,
    )
    newer = fetch_feed(
        spec.model_copy(update={"force_refetch": True}),
        tmp_path / "c",
        transport=_feed_transport(body=b"PK-y"),
        cache_catalog_path=catalog,
    )
    assert newer.read_bytes() == b"PK-y"
    pinned = fetch_feed(
        spec,
        tmp_path / "c",
        transport=_feed_transport(body=b"PK-y"),
        cache_catalog_path=catalog,
        expected_sha256=hashlib.sha256(b"PK-x").hexdigest(),
    )
    assert pinned.read_bytes() == b"PK-x"
    # an unpinned read gets the latest
    latest = fetch_feed(
        spec,
        tmp_path / "c",
        transport=_feed_transport(body=b"PK-y"),
        cache_catalog_path=catalog,
    )
    assert latest.read_bytes() == b"PK-y"


# --- A pasted link -----------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "http://feeds.example/gtfs.zip",
        "https://user:pass@feeds.example/gtfs.zip",
        "https://user@feeds.example/gtfs.zip",
        "https://feeds.example:8443/gtfs.zip",
        "file:///etc/passwd",
        "https:///gtfs.zip",
    ],
)
def test_a_link_must_be_plain_https(url: str) -> None:
    with pytest.raises(ValidationError):
        GtfsFetchSpec(provider="url", feed_id="link-1", url=url)


_LINKS = json.loads(
    (Path(__file__).parents[1] / "fixtures/gtfs_links.json").read_text()
)["links"]


def _takes(url: str) -> bool:
    try:
        GtfsFetchSpec(provider="url", feed_id="link-1", url=url)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("case", _LINKS, ids=lambda case: repr(case["typed"][:48]))
def test_the_server_reads_a_pasted_link_as_the_shared_cases_say(
    case: dict[str, Any],
) -> None:
    """The settings page stores a link as the browser reads it, only when this
    rule takes that reading; ``svelte/src/lib/api/gtfs.test.ts`` checks the
    page's rule on the same cases (plan GTFS-3 a). Several the browser repairs
    (``https:/host``, ``https://@host``) the rule refuses as typed."""
    assert _takes(case["typed"]) is case["server_as_typed"]
    if case["browser"] is not None:
        assert _takes(case["browser"]) is case["server"]
    else:
        assert case["server"] is False


def test_a_url_belongs_to_the_url_provider_only() -> None:
    with pytest.raises(ValidationError):
        GtfsFetchSpec(provider="url", feed_id="link-1")
    with pytest.raises(ValidationError):
        GtfsFetchSpec(
            provider="mobilitydatabase",
            feed_id="tfl",
            url="https://feeds.example/x.zip",
        )


def test_a_scoped_download_never_replaces_the_shared_copy(tmp_path: Path) -> None:
    """A link downloaded afresh for one owner while another owner's project pins
    the shared copy lands in a slot of its own: the pinned copy stays."""
    spec = GtfsFetchSpec(
        provider="url", feed_id="link-1", url="https://feeds.example/city/gtfs.zip"
    )
    shared = fetch_feed(spec, tmp_path, transport=_feed_transport(body=b"PK-a"))
    fresh = fetch_feed(
        spec.model_copy(update={"force_refetch": True}),
        tmp_path,
        transport=_feed_transport(body=b"PK-b"),
        cache_scope="owner:bob",
    )
    assert fresh != shared
    assert fresh.read_bytes() == b"PK-b"
    assert shared.read_bytes() == b"PK-a"


def test_a_link_is_fetched_from_where_it_points(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    spec = GtfsFetchSpec(
        provider="url", feed_id="link-1", url="https://feeds.example/city/gtfs.zip"
    )
    path = fetch_feed(spec, tmp_path, transport=_feed_transport(seen))
    assert path.read_bytes() == _BODY
    assert [_url(r) for r in seen] == ["https://feeds.example/city/gtfs.zip"]


def test_many_small_members_that_unpack_to_gigabytes_are_refused() -> None:
    """Each member under the 1 MiB floor of the per-member ratio, but 2,000 of
    them at 1,000:1 unpack to 2 GB from 2 MB: the whole zip's ratio refuses it
    (real feeds stay under 40:1)."""
    from zipfile import ZipInfo

    from ghsci.loaders.builtins._gtfs_fetch import check_feed_members

    members = []
    for i in range(2000):
        info = ZipInfo(f"f{i}.txt")
        info.file_size, info.compress_size = 2**20 - 1, 2**10
        members.append(info)
    with pytest.raises(GtfsFeedRefused, match="whole"):
        check_feed_members(members)
    real = ZipInfo("stop_times.txt")
    real.file_size, real.compress_size = 200 * 2**20, 10 * 2**20
    check_feed_members([real])


def test_a_project_config_cannot_steer_the_shared_download(tmp_path: Path) -> None:
    """``force_refetch`` (a rebuild of the cross-project cache entry) comes only
    from the apply's refresh intent, and a config's read timeout is not used."""
    from ghsci.loaders.builtins import _gtfs_fetch as fetch_module
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    seen: list[GtfsFetchSpec] = []

    def fetch(spec: GtfsFetchSpec, *_: object, **__: object) -> Path:
        seen.append(spec)
        return tmp_path / "f.zip"

    entry = {
        "provider": "mobilitydatabase",
        "feed_id": "mdb-1",
        "force_refetch": True,
        "timeout_s": 999_999.0,
    }
    params = {
        "feature_type_id": "ft",
        "fetch_feeds": [entry],
        "fetch_cache_dir": str(tmp_path),
        "representative_date": "20240515",
    }
    import pytest as _pytest

    with _pytest.MonkeyPatch.context() as mp:
        mp.setattr(fetch_module, "fetch_feed", fetch)
        GtfsLoader._download_fetched(params, force_refresh=False)
        GtfsLoader._download_fetched(params, force_refresh=True)
    assert [(s.force_refetch, s.timeout_s) for s in seen] == [
        (False, GtfsFetchSpec.model_fields["timeout_s"].default),
        (True, GtfsFetchSpec.model_fields["timeout_s"].default),
    ]


# --- A link's key (plan GTFS-5) ---------------------------------------------------


def test_a_link_key_is_put_back_only_on_the_request_that_fetches_the_file(
    tmp_path: Path,
) -> None:
    """The project keeps the link without its query; the fetch puts it back. The
    cache's own records name the link without it."""
    seen: list[httpx.Request] = []
    spec = GtfsFetchSpec(
        provider="url", feed_id="link-1", url="https://feeds.example/city/gtfs.zip"
    )
    path = fetch_feed(
        spec,
        tmp_path / "cache",
        link_query="api_key=s3cr3t",
        transport=_feed_transport(seen),
        cache_catalog_path=tmp_path / "catalog.sqlite",
    )
    assert path.read_bytes() == _BODY
    assert [_url(r) for r in seen] == [
        "https://feeds.example/city/gtfs.zip?api_key=s3cr3t"
    ]
    assert spec.url == "https://feeds.example/city/gtfs.zip"
    # Every file the fetch left, the catalog and its write-ahead log included.
    written = b""
    for stored in tmp_path.rglob("*"):
        assert "s3cr3t" not in str(stored)
        if stored.is_file():
            written += stored.read_bytes()
    assert b"s3cr3t" not in written
    assert b"https://feeds.example/city/gtfs.zip" in written  # the manifest's


def test_a_link_without_a_key_is_fetched_exactly_as_before(tmp_path: Path) -> None:
    spec = GtfsFetchSpec(
        provider="url", feed_id="link-1", url="https://f.example/g.zip"
    )
    assert (
        _gtfs_fetch.download_url_for(spec, api_key=None, cache_dir=None, transport=None)
        == _gtfs_fetch.download_url_for(
            spec, api_key=None, cache_dir=None, transport=None, link_query=None
        )
        == "https://f.example/g.zip"
    )


def test_a_run_puts_each_link_key_back_and_holds_links_to_a_deadline(
    tmp_path: Path,
) -> None:
    """The run's link downloads stop at the deployment's deadline in all, not only
    after a read goes quiet; a catalogue feed's download is as it was."""
    from ghsci.loaders.builtins import _gtfs_fetch as fetch_module
    from ghsci.loaders.builtins.gtfs import GtfsLoader

    seen: list[tuple[str, object, object]] = []

    def fetch(spec: GtfsFetchSpec, *_: object, **kwargs: object) -> Path:
        seen.append((spec.feed_id, kwargs.get("link_query"), kwargs.get("deadline_s")))
        return tmp_path / f"{spec.feed_id}.zip"

    params = {
        "feature_type_id": "ft",
        "fetch_feeds": [
            {
                "provider": "url",
                "feed_id": "link-1",
                "url": "https://feeds.example/g.zip",
            },
            {"provider": "mobilitydatabase", "feed_id": "mdb-1"},
        ],
        "link_queries": {"link-1": "api_key=s3cr3t", "mdb-1": "never=sent"},
        "fetch_link_deadline_s": 42.0,
        "fetch_cache_dir": str(tmp_path),
        "representative_date": "20240515",
    }
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(fetch_module, "fetch_feed", fetch)
        GtfsLoader._download_fetched(params, force_refresh=False)
    assert seen == [("link-1", "api_key=s3cr3t", 42.0), ("mdb-1", None, None)]
