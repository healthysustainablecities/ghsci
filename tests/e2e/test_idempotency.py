"""Tier 5 — Idempotency-Key behavior on POST /api/v1/projects/{id}/data-preparation/run."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.skip(  # PORT-TO-WORKFLOW
    reason="drives the deleted legacy run API (POST data-preparation/run / indicators/run / GET+SSE /runs); scenarios must be re-expressed against POST /workflow-runs + the workflow-state poll — tracked follow-up"
)


def _payload(year: int = 2024) -> dict:
    # Complete, apply-valid config via the shared factory. These
    # idempotency tests only vary ``target_year`` to produce a
    # different config hash for the same/different-body cases.
    return make_project_config(target_year=year).model_dump(mode="json", by_alias=True)


_KEY_A = "018f0c1f-7b2c-7c5e-8aaa-1d2c3a4b5c6d"
_KEY_B = "018f0c20-1234-7c5e-8aaa-1d2c3a4b5c6d"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


@pytest.mark.e2e
def test_missing_idempotency_key_is_allowed(
    client: TestClient, stub_apply_chain
) -> None:
    pid = str(uuid4())
    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run", json=_payload()
    )
    assert response.status_code == 202
    assert "idempotent-replayed" not in response.headers


@pytest.mark.e2e
def test_retry_with_same_key_returns_cached_body(
    client: TestClient, stub_apply_chain
) -> None:
    pid = str(uuid4())
    headers = {"Idempotency-Key": _KEY_A}
    first = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run", json=_payload(), headers=headers
    )
    assert first.status_code == 202
    second = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run", json=_payload(), headers=headers
    )
    assert second.status_code == 202
    assert second.headers.get("idempotent-replayed") == "true"
    assert second.json() == first.json()


@pytest.mark.e2e
def test_same_key_different_body_returns_409_conflict(
    client: TestClient, stub_apply_chain
) -> None:
    pid = str(uuid4())
    headers = {"Idempotency-Key": _KEY_A}
    first = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(year=2024),
        headers=headers,
    )
    assert first.status_code == 202

    conflict = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(year=2025),
        headers=headers,
    )
    assert conflict.status_code == 409
    body = conflict.json()
    assert body["code"] == "idempotency_key_conflict"
    assert conflict.headers["content-type"].startswith("application/problem+json")


@pytest.mark.e2e
def test_distinct_keys_create_distinct_snapshots(
    client: TestClient, stub_apply_chain
) -> None:
    pid = str(uuid4())
    a = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(year=2024),
        headers={"Idempotency-Key": _KEY_A},
    ).json()
    b = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(year=2024),
        headers={"Idempotency-Key": _KEY_B},
    ).json()
    # Same body → same snapshot id (server-side dedupe via config_hash)
    assert a["snapshot_id"] == b["snapshot_id"]


@pytest.mark.e2e
def test_invalid_idempotency_key_returns_problem_json(
    client: TestClient, stub_apply_chain
) -> None:
    pid = str(uuid4())
    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(),
        headers={"Idempotency-Key": "not-a-uuid"},
    )
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "invalid_idempotency_key"
    assert body["request_id"]
