"""Tier 5 — ``DELETE /api/v1/projects/{id}`` route behaviour."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_data_preparation,
)


@pytest.mark.e2e
def test_delete_project_returns_202_and_the_project_is_gone_immediately(
    tmp_path: Path,
) -> None:
    """202, and yet the project is already gone from the list.

    The first stage — destroying the authoritative row — runs inside the
    request, the way an account freeze does: an interactive caller asked for
    the project to go away, and it has. What is asynchronous is the part that
    takes minutes (the project database, the artifacts, the mirror rows), and
    the operation id is how it is followed.
    """

    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            attach_workflow_plane(
                create_app(backend, control_plane=make_control_plane(tmp_path))
            )
        )
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Atlas", "codename": "atlas"},
        )
        assert pid in {p["project_id"] for p in client.get("/api/v1/projects").json()}

        resp = client.delete(f"/api/v1/projects/{pid}")
        assert resp.status_code == 202, resp.text
        body = resp.json()
        assert body["project_id"] == pid
        assert body["cancellable"] is False
        assert pid not in {
            p["project_id"] for p in client.get("/api/v1/projects").json()
        }


@pytest.mark.e2e
def test_delete_unknown_project_returns_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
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
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        plane = app.state.control_plane
        seed_project(plane.project_config, pid, cfg)
        plane.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
        attach_workflow_plane(app)
        open_running_data_preparation(plane, pid)

        resp = TestClient(app).delete(f"/api/v1/projects/{pid}")
        assert resp.status_code == 409
        assert resp.json()["code"] == "conflict"
        assert "workflow" in resp.json()["detail"]
        # Refused before anything was mutated, so the retry is a retry.
        assert plane.project_config.get_project(pid).id == pid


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
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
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

        started = client.delete(f"/api/v1/projects/{pid}")
        assert started.status_code == 202, started.text
        # The mirror goes LAST, so this is the reconciler's work, not the
        # request's: `assert_not_busy` reads control-plane rows, and dropping
        # them early would make a project with files still on disk read as idle.
        _drain(app, pid)

        assert rows("projects") == 0
        assert rows("workflow_runs") == 0
        assert rows("phase_runs") == 0


def _drain(app: FastAPI, project_id: str) -> None:
    """Run the reconciler by hand until the operation is terminal.

    A TestClient app has no lifespan task advancing deletions, so a test that
    asserts on the END state has to be the runner. Same loop, no sleeping.
    """

    operation = app.state.deletion_service.run_to_completion(project_id)
    assert operation.stage == "done", operation.error_message


@pytest.mark.e2e
def test_a_stopped_deletion_is_readable_and_resumable(tmp_path: Path) -> None:
    """The whole reason 204 was wrong.

    A deletion that stops half-way used to be invisible: the ledger knew, and
    nothing served it. Now the 202 hands back an operation id that answers
    "what happened" after the project it names no longer exists, and `resume`
    is the explicit restart a terminal failure needs.
    """

    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        client = TestClient(app)
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "Atlas", "codename": "atlas"},
        )

        operation_id = client.delete(f"/api/v1/projects/{pid}").json()["operation_id"]

        status = client.get(f"/api/v1/project-deletions/{operation_id}")
        assert status.status_code == 200, status.text
        assert status.json()["project_id"] == pid
        # Past `pending`: the first stage ran inside the DELETE request.
        assert status.json()["status"] != "pending"
        assert status.json()["cancellable"] is False

        # Resume clears the error, the backoff and any stale claim — it does NOT
        # rewind progress. Only a `failed` operation goes back to the first
        # stage, and replaying from there is safe because every primitive treats
        # an absent target as success.
        resumed = client.post(f"/api/v1/project-deletions/{operation_id}/resume")
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["status"] == status.json()["status"]
        assert resumed.json()["error_category"] is None

        assert app.state.deletion_service.run_to_completion(pid).stage == "done"

        # Still readable once everything it describes is gone.
        after = client.get(f"/api/v1/project-deletions/{operation_id}").json()
        assert after["status"] == "done"
        # And a completed deletion has nothing left to resume.
        spent = client.post(f"/api/v1/project-deletions/{operation_id}/resume")
        assert spent.status_code == 409
        assert spent.json()["code"] == "deletion_not_resumable"


@pytest.mark.e2e
def test_an_unknown_deletion_operation_is_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        app = attach_workflow_plane(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )
        response = TestClient(app).get(f"/api/v1/project-deletions/{uuid4()}")
        assert response.status_code == 404
