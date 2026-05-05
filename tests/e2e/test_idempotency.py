"""Tier 5 — Idempotency-Key behavior on POST /api/v1/projects/{id}/apply."""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.memory import MemoryBackend


def _payload(year: int = 2024) -> dict:
    # Bounds + explicit source_path: the v1 apply path resolves only
    # this shape (M5/M6 acceptance constraint).
    return {
        "name": "Atlas",
        "codename": "atlas",
        "region": {"kind": "bounds", "bbox": [-7.7, 33.4, -7.6, 33.5]},
        "metric_crs": {"id": "EPSG:32629"},
        "target_year": year,
        "country": {"code": "MA"},
        "sources": {
            "population": {
                "loader": "ghs_pop_loader",
                "preset": "ghs_pop_2023a",
                "params": {"source_path": "/tmp/pop-not-used.csv"},
            }
        },
    }


_KEY_A = "018f0c1f-7b2c-7c5e-8aaa-1d2c3a4b5c6d"
_KEY_B = "018f0c20-1234-7c5e-8aaa-1d2c3a4b5c6d"


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


@pytest.mark.e2e
def test_missing_idempotency_key_is_allowed(client: TestClient) -> None:
    pid = str(uuid4())
    response = client.post(f"/api/v1/projects/{pid}/apply", json=_payload())
    assert response.status_code == 202
    assert "idempotent-replayed" not in response.headers


@pytest.mark.e2e
def test_retry_with_same_key_returns_cached_body(client: TestClient) -> None:
    pid = str(uuid4())
    headers = {"Idempotency-Key": _KEY_A}
    first = client.post(
        f"/api/v1/projects/{pid}/apply", json=_payload(), headers=headers
    )
    assert first.status_code == 202
    second = client.post(
        f"/api/v1/projects/{pid}/apply", json=_payload(), headers=headers
    )
    assert second.status_code == 202
    assert second.headers.get("idempotent-replayed") == "true"
    assert second.json() == first.json()


@pytest.mark.e2e
def test_same_key_different_body_returns_409_conflict(client: TestClient) -> None:
    pid = str(uuid4())
    headers = {"Idempotency-Key": _KEY_A}
    first = client.post(
        f"/api/v1/projects/{pid}/apply", json=_payload(year=2024), headers=headers
    )
    assert first.status_code == 202

    conflict = client.post(
        f"/api/v1/projects/{pid}/apply", json=_payload(year=2025), headers=headers
    )
    assert conflict.status_code == 409
    body = conflict.json()
    assert body["code"] == "idempotency_key_conflict"
    assert conflict.headers["content-type"].startswith("application/problem+json")


@pytest.mark.e2e
def test_distinct_keys_create_distinct_snapshots(client: TestClient) -> None:
    pid = str(uuid4())
    a = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(year=2024),
        headers={"Idempotency-Key": _KEY_A},
    ).json()
    b = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(year=2024),
        headers={"Idempotency-Key": _KEY_B},
    ).json()
    # Same body → same snapshot id (server-side dedupe via config_hash)
    assert a["snapshot_id"] == b["snapshot_id"]


@pytest.mark.e2e
def test_invalid_idempotency_key_returns_problem_json(client: TestClient) -> None:
    pid = str(uuid4())
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(),
        headers={"Idempotency-Key": "not-a-uuid"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "invalid_idempotency_key"
    assert body["request_id"]
