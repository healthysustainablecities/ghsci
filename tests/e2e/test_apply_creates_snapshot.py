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
from ghsci.settings import RegionFromBounds
from ghsci.storage.memory import MemoryBackend
from ghsci.testing import make_project_config


def _config_payload() -> dict:
    # Complete, apply-valid config via the shared factory; the
    # name/codename/region overrides keep this test's snapshot-
    # reference assertions (codename "sydney-1000") meaningful.
    return make_project_config(
        name="Sydney 1000-cities",
        codename="sydney-1000",
        region=RegionFromBounds(bbox=(150.5, -34.2, 150.6, -34.1)),
        target_year=2024,
    ).model_dump(mode="json", by_alias=True)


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
def test_save_intent_duplicate_codename_returns_409(client: TestClient) -> None:
    """A project claiming a codename another project already holds gets a typed
    409 (``precondition_failed``) via the StorageError handler — not a 500 from
    the DuckDB UNIQUE constraint. Apply goes through the same ``save_intent``
    (inside ``open_apply_atomic``), so this guards the apply path too."""
    first = client.post(f"/api/v1/projects/{uuid4()}", json=_config_payload())
    assert first.status_code == 200, first.text

    clash = client.post(f"/api/v1/projects/{uuid4()}", json=_config_payload())
    assert clash.status_code == 409, clash.text
    assert clash.headers["content-type"].startswith("application/problem+json")
    assert clash.json()["code"] == "precondition_failed"


@pytest.mark.e2e
def test_apply_returns_snapshot_reference(client: TestClient, stub_apply_chain) -> None:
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
