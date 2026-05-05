"""Tier 5 — ``POST /api/v1/projects/{id}/apply`` creates a snapshot.

The actual loader DAG + indicator execution lands in M5; the M1 stub
proves the API is wired through to the repository and returns a
snapshot reference clients can poll.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.memory import MemoryBackend


def _config_payload() -> dict:
    # v1 apply path resolves only RegionFromBounds + an explicit
    # source_path on population. M5/M6 acceptance docs the
    # constraint; expanded region kinds + HTTP fetch land with
    # the rasterio toolchain.
    return {
        "name": "Sydney 1000-cities",
        "codename": "sydney-1000",
        "region": {"kind": "bounds", "bbox": [150.5, -34.2, 150.6, -34.1]},
        "metric_crs": {"id": "EPSG:7856"},
        "target_year": 2024,
        "country": {"code": "AU"},
        "sources": {
            "population": {
                "loader": "ghs_pop_loader",
                "preset": "ghs_pop_2023a",
                "params": {"year": 2020, "source_path": "/tmp/pop-not-used.csv"},
            }
        },
    }


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


@pytest.mark.e2e
def test_save_intent_round_trip(client: TestClient) -> None:
    pid = str(uuid4())
    response = client.post(f"/api/v1/projects/{pid}", json=_config_payload())
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["project_id"] == pid
    assert body["codename"] == "sydney-1000"


@pytest.mark.e2e
def test_apply_returns_snapshot_reference(client: TestClient) -> None:
    pid = str(uuid4())
    response = client.post(f"/api/v1/projects/{pid}/apply", json=_config_payload())
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["project_id"] == pid
    # Run starts in 'running' (or already 'failed' if the background
    # dispatch raced ahead and tripped on the bogus source_path);
    # the contract is that a run row was created and addressable.
    assert body["status"] in ("pending", "running", "failed", "succeeded")
    assert body["config_version"] == 1
    assert len(body["config_hash"]) == 64
    assert "run_id" in body
    # idempotent re-apply returns same snapshot id (hash-based).
    again = client.post(f"/api/v1/projects/{pid}/apply", json=_config_payload())
    assert again.status_code == 202
    assert again.json()["snapshot_id"] == body["snapshot_id"]


@pytest.mark.e2e
def test_apply_rejects_unknown_field_with_problem_json(
    client: TestClient,
) -> None:
    payload = _config_payload()
    payload["unexpected"] = "boom"
    pid = str(uuid4())
    response = client.post(f"/api/v1/projects/{pid}/apply", json=payload)
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "request_validation_failed"
    assert response.headers["content-type"].startswith("application/problem+json")
