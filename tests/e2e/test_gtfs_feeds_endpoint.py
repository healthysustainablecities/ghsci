"""Tier 5 — GTFS feed discovery endpoint (``GET /api/v1/catalog/gtfs-feeds``)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.loaders.builtins import _gtfs_fetch
from ghsci.loaders.builtins._gtfs_fetch import GtfsFeedCandidate
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.e2e

_BBOX = "bbox=-0.5,51.4,0.1,51.6"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    # No deployment bound → no Transitland key (the keyless provider still works).
    with duckdb_backend(tmp_path) as backend, TestClient(create_app(backend)) as c:
        yield c


def test_invalid_bbox(client: TestClient) -> None:
    resp = client.get("/api/v1/catalog/gtfs-feeds?bbox=foo")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "invalid_bbox"


def test_unknown_provider(client: TestClient) -> None:
    resp = client.get(f"/api/v1/catalog/gtfs-feeds?{_BBOX}&provider=nope")
    assert resp.status_code == 400, resp.text
    assert resp.json()["code"] == "unknown_gtfs_provider"


def test_transitland_without_key_is_unavailable(client: TestClient) -> None:
    resp = client.get(f"/api/v1/catalog/gtfs-feeds?{_BBOX}&provider=transitland")
    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == "gtfs_provider_unavailable"


def test_mobilitydatabase_lists_feeds(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    cand = GtfsFeedCandidate(
        id="tfl",
        provider="mobilitydatabase",
        name="TfL",
        download_url="https://x/tfl/latest.zip",
    )
    monkeypatch.setattr(_gtfs_fetch, "discover_feeds", lambda *a, **k: [cand])
    resp = client.get(f"/api/v1/catalog/gtfs-feeds?{_BBOX}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["provider"] == "mobilitydatabase"
    assert body["feeds"][0]["id"] == "tfl"
    assert body["feeds"][0]["download_url"] == "https://x/tfl/latest.zip"
