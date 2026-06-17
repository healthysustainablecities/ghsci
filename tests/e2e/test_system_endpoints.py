"""Tier 5 — ``/api/v1/system/*`` + ``POST /projects/{id}/reset`` routes
(MemoryBackend). Filesystem effects are covered by the Tier-4 DuckDB test; here
we assert the HTTP contract: status codes, the in-flight 409 guard, and that a
reset keeps the project row while a factory reset removes everything.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId
from ghsci.storage.memory import MemoryBackend
from ghsci.testing import make_project_config


def _open_in_flight_run(backend: MemoryBackend, pid: ProjectId) -> None:
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )


@pytest.mark.e2e
def test_storage_usage_returns_zero_without_deployment() -> None:
    client = TestClient(create_app(MemoryBackend()))
    resp = client.get("/api/v1/system/storage")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body == {"categories": [], "total_bytes": 0}


@pytest.mark.e2e
def test_clear_cache_and_scratch_return_204() -> None:
    client = TestClient(create_app(MemoryBackend()))
    assert client.delete("/api/v1/system/cache").status_code == 204
    assert client.delete("/api/v1/system/scratch").status_code == 204


@pytest.mark.e2e
def test_reset_project_returns_204_and_keeps_project() -> None:
    client = TestClient(create_app(MemoryBackend()))
    pid = str(uuid4())
    client.put(
        f"/api/v1/projects/{pid}/draft", json={"name": "Turin", "codename": "turin"}
    )
    resp = client.post(f"/api/v1/projects/{pid}/reset")
    assert resp.status_code == 204, resp.text
    # Identity kept (reset wipes data, not config).
    assert pid in {p["project_id"] for p in client.get("/api/v1/projects").json()}


@pytest.mark.e2e
def test_reset_unknown_project_returns_404() -> None:
    client = TestClient(create_app(MemoryBackend()))
    resp = client.post(f"/api/v1/projects/{uuid4()}/reset")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


@pytest.mark.e2e
def test_reset_in_flight_project_returns_409() -> None:
    backend = MemoryBackend()
    client = TestClient(create_app(backend))
    pid = ProjectId(uuid4())
    _open_in_flight_run(backend, pid)
    resp = client.post(f"/api/v1/projects/{pid}/reset")
    assert resp.status_code == 409
    assert resp.json()["code"] == "conflict"


@pytest.mark.e2e
def test_factory_reset_returns_204_and_removes_all_projects() -> None:
    client = TestClient(create_app(MemoryBackend()))
    for codename in ("turin", "lisbon"):
        client.put(
            f"/api/v1/projects/{uuid4()}/draft",
            json={"name": codename.title(), "codename": codename},
        )
    assert len(client.get("/api/v1/projects").json()) == 2

    resp = client.post("/api/v1/system/reset")
    assert resp.status_code == 204, resp.text
    assert client.get("/api/v1/projects").json() == []


@pytest.mark.e2e
def test_system_mutations_blocked_by_in_flight_run() -> None:
    backend = MemoryBackend()
    client = TestClient(create_app(backend))
    _open_in_flight_run(backend, ProjectId(uuid4()))
    # Every system-wide mutation must refuse while a run is in flight.
    assert client.delete("/api/v1/system/cache").status_code == 409
    assert client.delete("/api/v1/system/scratch").status_code == 409
    assert client.delete("/api/v1/system/indicator-results").status_code == 409
    assert client.post("/api/v1/system/reset").status_code == 409


@pytest.mark.e2e
def test_delete_project_indicator_results_status_codes() -> None:
    client = TestClient(create_app(MemoryBackend()))
    pid = str(uuid4())
    client.put(
        f"/api/v1/projects/{pid}/draft", json={"name": "Turin", "codename": "turin"}
    )
    # No results yet → still a successful no-op.
    assert client.delete(f"/api/v1/projects/{pid}/indicator-results").status_code == 204
    # Unknown project → 404.
    assert (
        client.delete(f"/api/v1/projects/{uuid4()}/indicator-results").status_code
        == 404
    )


@pytest.mark.e2e
def test_delete_project_indicator_results_in_flight_409() -> None:
    backend = MemoryBackend()
    client = TestClient(create_app(backend))
    pid = ProjectId(uuid4())
    _open_in_flight_run(backend, pid)
    assert client.delete(f"/api/v1/projects/{pid}/indicator-results").status_code == 409


@pytest.mark.e2e
def test_delete_all_indicator_results_returns_204() -> None:
    client = TestClient(create_app(MemoryBackend()))
    assert client.delete("/api/v1/system/indicator-results").status_code == 204
