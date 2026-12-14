"""Tier 5 — ``GET /region`` is blocked only while a SUBPROCESS holds the DB.

A reader must wait only while an ingest **subprocess** holds the per-project DB
read-write (DuckDB blocks the cross-process open → ``DbLockedError``). An
in-process compute shares the API connection (MVCC), so the region read is served
normally. The endpoint therefore guards on ``project_db_locked`` (a subprocess
holds the file, tracked in ``app.state.workers``), not on any in-flight run.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane


@contextmanager
def _seeded(tmp_path: Path) -> Iterator[tuple[TestClient, Any, ProjectId]]:
    with duckdb_backend(tmp_path) as backend:
        plane = make_control_plane(tmp_path)
        client = TestClient(
            attach_workflow_plane(create_app(backend, control_plane=plane))
        )
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        seed_project(plane.project_config, pid, cfg)
        yield client, backend, pid


@pytest.mark.e2e
def test_region_blocked_only_while_subprocess_holds_db(tmp_path: Path) -> None:
    with _seeded(tmp_path) as (client, backend, pid):
        from uuid import UUID as _UUID

        from tests._support.workflow_plane import open_running_data_preparation

        phase = open_running_data_preparation(client.app.state.control_plane, pid)
        # In flight but NO subprocess holds the DB → the guard passes; the
        # endpoint opens the DB and (no region feature) returns a normal 404,
        # NOT 409.
        assert client.get(f"/api/v1/projects/{pid}/region").status_code == 404
        # A subprocess ingest holds the file cross-process → 409 until it exits.
        client.app.state.worker_supervisor._workers[_UUID(phase.id)] = object()  # noqa: SLF001
        resp = client.get(f"/api/v1/projects/{pid}/region")
        assert resp.status_code == 409, resp.text
        assert resp.json()["code"] == "pipeline_running"


@pytest.mark.e2e
def test_region_opens_normally_when_no_apply_in_flight(tmp_path: Path) -> None:
    # No in-flight run ⇒ the guard passes and the endpoint opens the project DB;
    # with no region feature it's a normal 404 (proves the guard didn't change the
    # happy path).
    with _seeded(tmp_path) as (client, _backend, pid):
        resp = client.get(f"/api/v1/projects/{pid}/region")
        assert resp.status_code == 404
