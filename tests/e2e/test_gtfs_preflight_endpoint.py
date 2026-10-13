"""Tier 5 — GTFS preflight endpoint."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.loaders.builtins import _gtfs_fetch
from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedCandidate, GtfsFetchSpec
from ghsci.settings import DeploymentConfig
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.e2e


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend, TestClient(create_app(backend)) as c:
        yield c


def _write_feed(path: Path, *, stop_lat: float = 45.0, stop_lon: float = 7.0) -> None:
    files = {
        "agency.txt": (
            "agency_id,agency_name,agency_url,agency_timezone\n"
            "a,Transit Agency,https://example.test,Europe/Rome\n"
        ),
        "stops.txt": f"stop_id,stop_name,stop_lat,stop_lon\ns1,Main,{stop_lat},{stop_lon}\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_type\nr1,a,1,3\n",
        "trips.txt": "route_id,service_id,trip_id,direction_id\nr1,wk,t1,\n",
        "stop_times.txt": (
            "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
            "t1,07:00:00,07:00:00,s1,1\n"
        ),
        "calendar.txt": (
            "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
            "wk,1,1,1,1,1,0,0,20240101,20241231\n"
        ),
    }
    with ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)


def test_preflight_uploaded_source_path(client: TestClient, tmp_path: Path) -> None:
    feed = tmp_path / "feed.zip"
    _write_feed(feed)

    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={
            "source_path": str(feed),
            "representative_date": "20240117",
            "bbox": [6.9, 44.9, 7.1, 45.1],
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "warning"
    assert body["summary"]["in_window_trip_count"] == 1
    assert body["summary"]["served_stop_count_in_aoi"] == 1
    assert any("direction_id" in warning for warning in body["warnings"])


def test_preflight_uploaded_source_path_outside_aoi(
    client: TestClient, tmp_path: Path
) -> None:
    feed = tmp_path / "feed.zip"
    _write_feed(feed)

    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={
            "source_path": str(feed),
            "representative_date": "20240117",
            "bbox": [-1.0, 50.0, 0.0, 51.0],
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "error"
    assert body["summary"]["served_stop_count_in_aoi"] == 0
    assert any("project area" in error for error in body["errors"])


def test_preflight_requires_one_target(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={"representative_date": "20240117"},
    )

    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "invalid_gtfs_preflight_target"


def test_preflight_fetch_spec_uses_fetcher(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed = tmp_path / "feed.zip"
    _write_feed(feed)

    def fake_fetch(*args: object, **kwargs: object) -> Path:
        return feed

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", fake_fetch)
    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={
            "fetch": {
                "provider": "mobilitydatabase",
                "feed_id": "mdb-1",
                "download_url": "https://example.test/feed.zip",
            },
            "representative_date": "20240117",
            "bbox": [6.9, 44.9, 7.1, 45.1],
        },
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["summary"]["stop_count"] == 1


def test_preflight_never_downloads_a_url_the_client_sends(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server resolves the feed id against its own catalogue copy. A URL, a
    cache bypass or a timeout in the request is ignored, never fetched."""
    feed = tmp_path / "feed.zip"
    _write_feed(feed)
    client.app.state.deployment = DeploymentConfig.model_validate(
        {"cache": {"dir": str(tmp_path / "cache")}}
    )
    monkeypatch.setattr(
        _gtfs_fetch,
        "_mobilitydb_csv_text",
        lambda **_: "id,urls.latest\nmdb-1,https://files.example/mdb-1/latest.zip\n",
    )
    fetched: list[tuple[str, dict[str, object]]] = []

    def fake_download(url: str, dest: Path, **kwargs: object) -> None:
        fetched.append((url, kwargs))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(feed.read_bytes())

    monkeypatch.setattr(_gtfs_fetch, "download_to_file", fake_download)

    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={
            "fetch": {
                "provider": "mobilitydatabase",
                "feed_id": "mdb-1",
                "download_url": "http://169.254.169.254/latest/meta-data/",
                "timeout_s": 86400,
                "force_refetch": True,
            },
            "representative_date": "20240117",
        },
    )

    assert resp.status_code == 200, resp.text
    assert [url for url, _ in fetched] == ["https://files.example/mdb-1/latest.zip"]
    assert fetched[0][1]["timeout_s"] == 600.0


def test_preflight_source_path_respects_uploads_dir_sandbox(
    client: TestClient, tmp_path: Path
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    outside = tmp_path / "outside.zip"
    _write_feed(outside)
    client.app.state.deployment = DeploymentConfig.model_validate(
        {"storage": {"uploads_dir": str(uploads)}}
    )

    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={"source_path": str(outside), "representative_date": "20240117"},
    )

    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "invalid_gtfs_preflight_request"
    assert "uploaded GTFS file" in resp.json()["detail"]


def test_preflight_accepts_bundled_example_locator_in_uploads_mode(
    client: TestClient, tmp_path: Path
) -> None:
    """The example's feed is referenced by its ``package://`` locator and lives
    outside ``uploads_dir`` — the same exact-file allowlist the apply path uses
    must admit it here, or preflight rejects a feed the apply accepts."""
    from ghsci.bundled_data import LAS_PALMAS_GTFS_ZIP, bundled_data_locator

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    client.app.state.deployment = DeploymentConfig.model_validate(
        {"storage": {"uploads_dir": str(uploads)}}
    )

    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={
            "source_path": bundled_data_locator(LAS_PALMAS_GTFS_ZIP),
            "representative_date": "20230419",
        },
    )

    assert resp.status_code == 200, resp.text


def test_preflight_rejects_malformed_locator(client: TestClient) -> None:
    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={
            "source_path": "package://ghsci.loaders.data/../../etc/passwd",
            "representative_date": "20240117",
        },
    )

    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "invalid_gtfs_preflight_request"


def test_preflight_provider_error_does_not_leak_api_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GHSCI_GTFS__TRANSITLAND_API_KEY", "super-secret-key")

    def fake_fetch(*args: object, **kwargs: object) -> Path:
        raise RuntimeError("download failed with super-secret-key")

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", fake_fetch)
    resp = client.post(
        "/api/v1/gtfs/preflight",
        json={
            "fetch": {"provider": "transitland", "feed_id": "feed-1"},
            "representative_date": "20240117",
        },
    )

    assert resp.status_code == 502, resp.text
    assert "super-secret-key" not in resp.text


def test_verified_discovery_rejects_malformed_german_bbox_and_returns_local_feed(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_feed = tmp_path / "gtt.zip"
    _write_feed(local_feed, stop_lat=45.07, stop_lon=7.68)

    def fake_discover(*args: object, **kwargs: object) -> list[GtfsFeedCandidate]:
        return [
            GtfsFeedCandidate(
                id="mdb-769",
                provider="mobilitydatabase",
                name="German weak feed",
                operator="bodo Verkehrsverbund",
                location="Landkreis Ravensburg · Baden-Württemberg · DE",
                bbox=(0.0, 0.0, 21.2676592, 52.5070226),
                download_url="https://example.test/de.zip",
            ),
            GtfsFeedCandidate(
                id="mdb-2687",
                provider="mobilitydatabase",
                name="Gruppo Torinese Trasporti",
                operator="GTT",
                location="Agliè · Piemont · IT",
                bbox=(7.14396, 44.3852, 8.45961, 45.55424),
                download_url="https://example.test/gtt.zip",
            ),
        ]

    def fake_fetch(spec: GtfsFetchSpec, *args: object, **kwargs: object) -> Path:
        assert spec.feed_id == "mdb-2687"
        return local_feed

    monkeypatch.setattr(_gtfs_fetch, "discover_feeds", fake_discover)
    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", fake_fetch)

    resp = client.post(
        "/api/v1/gtfs/discover-verified",
        json={
            "provider": "mobilitydatabase",
            "bbox": [7.57, 45.0, 7.78, 45.15],
            "representative_date": "20240117",
            "country_code": "IT",
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [feed["id"] for feed in body["feeds"]] == ["mdb-2687"]
    assert body["feeds"][0]["preflight"]["summary"]["served_stop_count_in_aoi"] == 1
    assert body["rejected_count"] == 1
    assert body["rejection_reasons"]["provider bbox appears malformed"] == 1


def test_verified_discovery_rejects_candidate_without_served_stops_in_aoi(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside_feed = tmp_path / "outside.zip"
    _write_feed(outside_feed, stop_lat=46.0, stop_lon=9.0)

    monkeypatch.setattr(
        _gtfs_fetch,
        "discover_feeds",
        lambda *args, **kwargs: [
            GtfsFeedCandidate(
                id="outside",
                provider="mobilitydatabase",
                name="Outside feed",
                operator="Outside",
                location="Outside · IT",
                bbox=(7.0, 44.0, 9.5, 46.5),
                download_url="https://example.test/outside.zip",
            )
        ],
    )
    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", lambda *args, **kwargs: outside_feed)

    resp = client.post(
        "/api/v1/gtfs/discover-verified",
        json={
            "provider": "mobilitydatabase",
            "bbox": [7.57, 45.0, 7.78, 45.15],
            "representative_date": "20240117",
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["feeds"] == []
    assert body["rejected_count"] == 1
    assert "project area" in body["rejected"][0]["rejection_reason"]


def test_verified_discovery_allows_country_mismatch_when_preflight_proves_aoi_service(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed = tmp_path / "cross_border.zip"
    _write_feed(feed, stop_lat=45.07, stop_lon=7.68)

    monkeypatch.setattr(
        _gtfs_fetch,
        "discover_feeds",
        lambda *args, **kwargs: [
            GtfsFeedCandidate(
                id="cross-border",
                provider="mobilitydatabase",
                name="Cross-border service",
                operator="Cross-border",
                location="Nearby · DE",
                bbox=(7.55, 45.0, 7.8, 45.2),
                download_url="https://example.test/cross.zip",
            )
        ],
    )
    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", lambda *args, **kwargs: feed)

    resp = client.post(
        "/api/v1/gtfs/discover-verified",
        json={
            "provider": "mobilitydatabase",
            "bbox": [7.57, 45.0, 7.78, 45.15],
            "representative_date": "20240117",
            "country_code": "IT",
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [feed["id"] for feed in body["feeds"]] == ["cross-border"]
    assert body["feeds"][0]["match_quality"] == "weak_metadata"


def test_verified_discovery_fetches_candidates_concurrently(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All six candidates are fetched at the same time, and come back in input order.

    Proven with a rendezvous, not a stopwatch: every stubbed download waits at a
    barrier until all six are in flight, so a serial (or narrower) pool can never
    get past it. The old wall-clock bound (6 x 0.3s in under 1s) failed on the
    shared CI host whenever the machine was busy, while the code was correct.
    """
    feed = tmp_path / "feed.zip"
    _write_feed(feed, stop_lat=45.07, stop_lon=7.68)
    ids = [f"feed-{i}" for i in range(6)]

    monkeypatch.setattr(
        _gtfs_fetch,
        "discover_feeds",
        lambda *args, **kwargs: [
            GtfsFeedCandidate(
                id=feed_id,
                provider="mobilitydatabase",
                name=feed_id,
                operator="Operator",
                location="Torino · IT",
                bbox=(7.55, 45.0, 7.8, 45.2),
                download_url=f"https://example.test/{feed_id}.zip",
            )
            for feed_id in ids
        ],
    )

    # The timeout only bounds a deadlock; it is not a performance budget.
    all_in_flight = threading.Barrier(len(ids), timeout=30)
    serialised: list[str] = []

    def rendezvous_fetch(spec: GtfsFetchSpec, *args: object, **kwargs: object) -> Path:
        try:
            all_in_flight.wait()
        except threading.BrokenBarrierError:
            serialised.append(spec.feed_id)
        return feed

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", rendezvous_fetch)

    resp = client.post(
        "/api/v1/gtfs/discover-verified",
        json={
            "provider": "mobilitydatabase",
            "bbox": [7.57, 45.0, 7.78, 45.15],
            "representative_date": "20240117",
            "country_code": "IT",
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert not serialised, (
        f"downloads did not all run at once — {sorted(serialised)} gave up waiting"
    )
    # Every feed is identical, so the sort is a no-op and input order survives.
    assert [f["id"] for f in body["feeds"]] == ids


def test_verified_discovery_keeps_rejections_in_input_order(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A download failure is attributed to the candidate that caused it.

    Under a pool the results arrive out of order, so pairing them back to their
    candidate by position is the thing that can silently break — and it would
    break as a WRONG feed name next to a rejection reason, not as an error.
    """
    feed = tmp_path / "feed.zip"
    _write_feed(feed, stop_lat=45.07, stop_lon=7.68)
    ids = [f"feed-{i}" for i in range(6)]

    monkeypatch.setattr(
        _gtfs_fetch,
        "discover_feeds",
        lambda *args, **kwargs: [
            GtfsFeedCandidate(
                id=feed_id,
                provider="mobilitydatabase",
                name=feed_id,
                operator="Operator",
                location="Torino · IT",
                bbox=(7.55, 45.0, 7.8, 45.2),
                download_url=f"https://example.test/{feed_id}.zip",
            )
            for feed_id in ids
        ],
    )

    def flaky_fetch(spec: GtfsFetchSpec, *args: object, **kwargs: object) -> Path:
        # The earliest candidates sleep longest, so completion order is the
        # reverse of input order and a positional mix-up cannot hide.
        time.sleep(0.05 * (len(ids) - int(spec.feed_id.split("-")[1])))
        if spec.feed_id in {"feed-1", "feed-4"}:
            raise RuntimeError("boom")
        return feed

    monkeypatch.setattr(_gtfs_fetch, "fetch_feed", flaky_fetch)

    resp = client.post(
        "/api/v1/gtfs/discover-verified",
        json={
            "provider": "mobilitydatabase",
            "bbox": [7.57, 45.0, 7.78, 45.15],
            "representative_date": "20240117",
            "country_code": "IT",
        },
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [r["id"] for r in body["rejected"]] == ["feed-1", "feed-4"]
    assert {r["rejection_reason"] for r in body["rejected"]} == {"download failed"}
    assert [f["id"] for f in body["feeds"]] == ["feed-0", "feed-2", "feed-3", "feed-5"]
