"""Tier 5 — ``GET /region`` guards against an in-flight apply.

While an apply runs, its worker holds the project DB read-write exclusively. The
current-region endpoint (which the Explore map fires on open) must NOT open the
project DB then — it would collide with the worker's lock (a ``DbLockedError``).
Like the layers routes, it returns ``pipeline_running`` until the apply finishes.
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
def test_region_returns_pipeline_running_while_apply_in_flight() -> None:
    client, backend, pid = _seeded()
    snap = backend.project_config.create_snapshot(
        pid, make_project_config(), source="api", code_version="t"
    )
    backend.run.open_run(  # pending ⇒ in-flight
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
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
