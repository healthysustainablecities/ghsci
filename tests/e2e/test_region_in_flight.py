"""Tier 5 — ``GET /region`` is blocked only while a SUBPROCESS holds the DB.

A reader must wait only while an ingest **subprocess** holds the per-project DB
read-write (DuckDB blocks the cross-process open → ``DbLockedError``). An
in-process compute shares the API connection (MVCC), so the region read is served
normally. The endpoint therefore guards on ``project_db_locked`` (a subprocess
holds the file, tracked in ``app.state.workers``), not on any in-flight run.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId
from ghsci.storage.memory import MemoryBackend
from ghsci.testing import make_project_config


def _seeded() -> tuple[TestClient, MemoryBackend, ProjectId]:
    backend = MemoryBackend()
    client = TestClient(create_app(backend))
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    return client, backend, pid


@pytest.mark.e2e
def test_region_blocked_only_while_subprocess_holds_db() -> None:
    client, backend, pid = _seeded()
    snap = backend.project_config.create_snapshot(
        pid, make_project_config(), source="api", code_version="t"
    )
    run = backend.run.open_run(  # pending ⇒ in-flight
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    # In flight but NO subprocess holds the DB → the guard passes; the endpoint
    # opens the DB and (no region feature) returns a normal 404, NOT 409.
    assert client.get(f"/api/v1/projects/{pid}/region").status_code == 404
    # A subprocess ingest holds the file cross-process → 409 until it exits.
    client.app.state.worker_supervisor._workers[run.id] = object()  # noqa: SLF001
    resp = client.get(f"/api/v1/projects/{pid}/region")
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "pipeline_running"


@pytest.mark.e2e
def test_region_opens_normally_when_no_apply_in_flight() -> None:
    # No in-flight run ⇒ the guard passes and the endpoint opens the project DB;
    # with no region feature it's a normal 404 (proves the guard didn't change the
    # happy path).
    client, _backend, pid = _seeded()
    resp = client.get(f"/api/v1/projects/{pid}/region")
    assert resp.status_code == 404
