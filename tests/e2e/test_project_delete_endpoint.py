"""Tier 5 — ``DELETE /api/v1/projects/{id}`` route behaviour."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings.examples import LAS_PALMAS_EXAMPLE_CODENAME
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import (
    attach_workflow_plane,
    open_running_data_preparation,
)


@pytest.mark.e2e
def test_delete_project_returns_204_and_removes_it(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend))
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Atlas", "codename": "atlas"},
        )
        assert pid in {p["project_id"] for p in client.get("/api/v1/projects").json()}

        resp = client.delete(f"/api/v1/projects/{pid}")
        assert resp.status_code == 204, resp.text
        assert resp.content == b""
        assert pid not in {
            p["project_id"] for p in client.get("/api/v1/projects").json()
        }


@pytest.mark.e2e
def test_delete_builtin_example_returns_403(tmp_path: Path) -> None:
    """The seeded Las Palmas fixture is protected — the DELETE route refuses it
    (403) even though ``backend.delete_project`` itself would remove it (that's
    what factory reset relies on). Also confirms ``seed_builtin_examples=True``
    actually seeds via ``create_app``."""
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend, seed_builtin_examples=True))
        example = next(
            p
            for p in client.get("/api/v1/projects").json()
            if p["codename"] == LAS_PALMAS_EXAMPLE_CODENAME
        )

        resp = client.delete(f"/api/v1/projects/{example['project_id']}")
        assert resp.status_code == 403, resp.text
        assert resp.json()["code"] == "protected_project"
        # Still present after the refused delete.
        assert example["project_id"] in {
            p["project_id"] for p in client.get("/api/v1/projects").json()
        }


@pytest.mark.e2e
def test_delete_unknown_project_returns_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(create_app(backend))
        resp = client.delete(f"/api/v1/projects/{uuid4()}")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"


@pytest.mark.e2e
def test_delete_in_flight_project_returns_409(tmp_path: Path) -> None:
    """A live workflow refuses the delete — and the project survives it.

    The blocking state used to be a hand-written ``pending`` row in the legacy
    ``runs`` table; nothing has written that table since the workflow cutover,
    so it tested a refusal production could no longer produce on purpose (only
    by accident, from a stale row, which is the bug this replaced).
    """
    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        backend.project_config.save_intent(pid, cfg)
        backend.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
        app = create_app(backend)
        attach_workflow_plane(app, tmp_path)
        open_running_data_preparation(app.state.control_plane, pid)

        resp = TestClient(app).delete(f"/api/v1/projects/{pid}")
        assert resp.status_code == 409
        assert resp.json()["code"] == "conflict"
        assert "workflow" in resp.json()["detail"]
        # Refused before anything was mutated, so the retry is a retry.
        assert backend.project_config.get_project(pid).id == pid


@pytest.mark.e2e
def test_delete_project_empties_the_control_plane(tmp_path: Path) -> None:
    """The route must not leave workflow history behind.

    `SqliteProjectConfigRepository.delete_project` had no production caller, so
    the mirror `projects` row survived every deletion — and every
    `ON DELETE CASCADE` in the workflow schema keys off that row. The control
    plane therefore accumulated a permanent record of every project ever
    deleted: workflow runs, phase runs, task runs, attempts, incidents, cache
    bindings. This asserts through the real route, because the route is where
    the two tiers are sequenced.
    """

    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(create_app(backend), tmp_path)
        client = TestClient(app)
        plane = app.state.control_plane
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Atlas", "codename": "atlas"},
        )
        from uuid import UUID

        open_running_data_preparation(plane, ProjectId(UUID(pid)))
        # Settle it: a RUNNING workflow is refused by `assert_not_busy` (409),
        # and the history that leaks is precisely the history of finished work.
        plane._con.execute(  # noqa: SLF001
            "UPDATE workflow_runs SET status = 'succeeded'"
        )
        plane._con.execute("UPDATE phase_runs SET status = 'succeeded'")  # noqa: SLF001
        plane._con.commit()  # noqa: SLF001

        def rows(table: str) -> int:
            return plane._con.execute(  # noqa: SLF001 - inspecting the tables
                f"SELECT count(*) FROM {table}"
            ).fetchone()[0]

        assert rows("workflow_runs") == 1, "fixture must seed real history"

        assert client.delete(f"/api/v1/projects/{pid}").status_code == 204

        assert rows("projects") == 0
        assert rows("workflow_runs") == 0
        assert rows("phase_runs") == 0
