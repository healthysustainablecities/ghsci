"""Tier 5 — incident + run-diagnostics HTTP contract.

Workflow incidents live in the SQLite control plane, so every route reads there.
The property these tests defend is **survival**: incidents are the record of why
a project failed and must stay reachable when the phase run they name is gone,
so the endpoints are exercised both with and without the run row.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.incident import FailureEnvelope, IncidentWrite
from ghsci.storage.interfaces.workflow import TaskRunRow
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.paging import walk_pages
from tests._support.workflow_plane import (
    attach_workflow_plane,
    make_control_plane,
    open_running_phase,
)

pytestmark = pytest.mark.e2e


def _envelope(
    *,
    error_code: str = "db_invalidated",
    severity: str = "fatal",
    occurred_at: datetime | None = None,
    component: str = "loader.sample_points",
    database_invalidated: bool = True,
    retryable: bool = False,
) -> FailureEnvelope:
    return FailureEnvelope(
        incident_id=str(uuid4()),
        error_code=error_code,
        severity=severity,  # type: ignore[arg-type]
        retryable=retryable,
        database_invalidated=database_invalidated,
        component=component,
        operation="execute",
        user_message="Project storage stopped safely.",
        technical_summary="DuckDB database invalidated by a fatal error",
        runtime_versions={"duckdb": "1.5.5"},
        diagnostic_context={"subtype": "geometry_shredding_checkpoint"},
        occurred_at=occurred_at or datetime.now(UTC),
        log_artifact_uri="artifacts/p/runs/r/diagnostics",
    )


def _register(backend: Any, pid: Any) -> None:
    """Projects still exist in the global store; only incidents moved."""
    backend.project_config.save_intent(ProjectId(pid), make_project_config())


def _app(backend: Any, tmp_path: Path) -> tuple[TestClient, Any]:
    app = attach_workflow_plane(
        create_app(backend, control_plane=make_control_plane(tmp_path))
    )
    return TestClient(app), app.state.control_plane


def _record(plane: Any, pid: Any, **kwargs: Any) -> Any:
    envelope = kwargs.pop("envelope", None) or _envelope()
    return plane.incident.record(
        IncidentWrite.from_envelope(
            envelope, project_id=str(pid), code_version="test-sha", **kwargs
        )
    )


def _add_tasks(plane: Any, phase: Any, *tasks: tuple[str, str, str]) -> list[str]:
    """One DAG per phase run: ``(node_ref, status, error)`` for each task."""
    rows = [
        TaskRunRow(
            id=str(uuid4()),
            phase_run_id=phase.id,
            task_key=node_ref,
            task_kind="loader_step",
            node_ref=node_ref,
            required=True,
            status=status,  # type: ignore[arg-type]
            error=error,
            created_at=datetime.now(UTC),
        )
        for node_ref, status, error in tasks
    ]
    plane.workflow.create_tasks(rows, [])
    return [r.id for r in rows]


def _seed_failed_phase(plane: Any) -> tuple[Any, Any, str]:
    """One project, one phase run, one failed task with its own incident."""
    pid = uuid4()
    phase = open_running_phase(plane, pid, "data_preparation")
    (task_id,) = _add_tasks(
        plane, phase, ("derived.sample_points.derive", "failed", "fatal")
    )
    _record(plane, pid, run_id=phase.id, task_id=task_id)
    return pid, phase, task_id


def test_a_workflow_incident_is_served_by_id(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid, phase, _tid = _seed_failed_phase(plane)
        incident_id = plane.incident.list_for_run(phase.id)[0].id

        body = client.get(f"/api/v1/incidents/{incident_id}").json()

        assert body["id"] == incident_id
        assert body["error_code"] == "db_invalidated"


def test_a_workflow_incident_is_listed_for_its_run_and_project(
    tmp_path: Path,
) -> None:
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid, phase, _tid = _seed_failed_phase(plane)
        _register(backend, pid)
        incident_id = plane.incident.list_for_run(phase.id)[0].id

        by_run = client.get(f"/api/v1/runs/{phase.id}/incidents").json()["items"]
        by_project = client.get(f"/api/v1/projects/{pid}/incidents").json()["items"]

        assert [i["id"] for i in by_run] == [incident_id]
        assert [i["id"] for i in by_project] == [incident_id]


def test_diagnostics_joins_the_incident_to_its_failed_step(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        _pid, phase, task_id = _seed_failed_phase(plane)

        body = client.get(f"/api/v1/runs/{phase.id}/diagnostics").json()

        assert body["run_available"] is True
        assert len(body["failed_steps"]) == 1
        step = body["failed_steps"][0]
        assert step["task_id"] == task_id
        assert step["node_ref"] == "derived.sample_points.derive"
        assert step["error_code"] == "db_invalidated"
        assert step["database_invalidated"] is True
        assert step["retryable"] is False
        # Its OWN incident, not the run root's — the fallback did not fire.
        assert step["from_run_root"] is False


def test_diagnostics_falls_back_to_the_run_root_for_a_task_without_one(
    tmp_path: Path,
) -> None:
    """A worker crash fails several tasks and produces ONE run-scoped incident.

    Without the fallback those tasks would render as failures with no
    explanation, while the incident that explains all of them sat unreferenced.
    """
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid = uuid4()
        phase = open_running_phase(plane, pid, "data_preparation")
        _add_tasks(
            plane,
            phase,
            ("derived.step0.derive", "failed", "crashed"),
            ("derived.step1.derive", "failed", "crashed"),
        )
        _record(
            plane,
            pid,
            run_id=phase.id,
            envelope=_envelope(
                error_code="worker_process_crash",
                severity="error",
                component="worker",
                database_invalidated=False,
            ),
        )

        body = client.get(f"/api/v1/runs/{phase.id}/diagnostics").json()

        assert len(body["failed_steps"]) == 2
        assert all(
            s["error_code"] == "worker_process_crash" for s in body["failed_steps"]
        )
        # The flag is what lets the UI say this once instead of twice.
        assert all(s["from_run_root"] is True for s in body["failed_steps"])


def test_a_failed_task_with_no_incident_reports_unknown(tmp_path: Path) -> None:
    """Nothing is known about the database's condition, so the code is
    ``unknown_error`` and not retryable."""
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        phase = open_running_phase(plane, uuid4(), "data_preparation")
        _add_tasks(plane, phase, ("derived.osm.derive", "failed", "legacy boom"))

        step = client.get(f"/api/v1/runs/{phase.id}/diagnostics").json()[
            "failed_steps"
        ][0]

        assert step["incident_id"] is None
        assert step["error_code"] == "unknown_error"
        assert step["retryable"] is False
        assert step["technical_summary"] == "legacy boom"


def test_skipped_cascade_tasks_are_not_reported_as_failures(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        phase = open_running_phase(plane, uuid4(), "data_preparation")
        _add_tasks(
            plane,
            phase,
            ("derived.sample_points.derive", "failed", "fatal"),
            ("derived.gtfs.derive", "skipped", ""),
        )

        body = client.get(f"/api/v1/runs/{phase.id}/diagnostics").json()

        assert [s["node_ref"] for s in body["failed_steps"]] == [
            "derived.sample_points.derive"
        ]


def test_incidents_stay_reachable_without_a_run(tmp_path: Path) -> None:
    """The incident is the only record of what happened once its phase run is
    gone: every route must still answer."""
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid = uuid4()
        _register(backend, pid)
        run_id = uuid4()
        plane.project_config.save_draft(
            pid, name="x", codename="x", config={}, create_if_absent=True
        )
        incident_id = _record(plane, pid, run_id=str(run_id)).id

        diag = client.get(f"/api/v1/runs/{run_id}/diagnostics")
        assert diag.status_code == 200
        assert diag.json()["run_available"] is False
        assert diag.json()["root_incident"]["id"] == incident_id
        assert diag.json()["failed_steps"] == []

        by_run = client.get(f"/api/v1/runs/{run_id}/incidents")
        assert [i["id"] for i in by_run.json()["items"]] == [incident_id]

        by_project = client.get(f"/api/v1/projects/{pid}/incidents")
        assert [i["id"] for i in by_project.json()["items"]] == [incident_id]

        by_id = client.get(f"/api/v1/incidents/{incident_id}")
        assert by_id.json()["error_code"] == "db_invalidated"


def test_a_never_run_project_lists_no_incidents(tmp_path: Path) -> None:
    """A project known only to the global store (it never ran a workflow, so the
    plane has no row for it) is a 200 with nothing, not a 404."""
    with duckdb_backend(tmp_path) as backend:
        client, _plane = _app(backend, tmp_path)
        pid = uuid4()
        _register(backend, pid)

        response = client.get(f"/api/v1/projects/{pid}/incidents")

        assert response.status_code == 200
        assert response.json()["items"] == []


def test_project_incident_with_no_run_is_listed(tmp_path: Path) -> None:
    """Indicator pre-run failures resolve schedulability before opening a run,
    so a genuine failure there has no run to attach to at all."""
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid = uuid4()
        _register(backend, pid)
        plane.project_config.save_draft(
            pid, name="x", codename="x", config={}, create_if_absent=True
        )
        record = _record(plane, pid, envelope=_envelope(component="indicators"))

        items = client.get(f"/api/v1/projects/{pid}/incidents").json()["items"]

        assert [i["id"] for i in items] == [record.id]
        assert items[0]["run_id"] is None


def test_keyset_paging_neither_duplicates_nor_skips(tmp_path: Path) -> None:
    """Five incidents, pages of two, with a **fully tied** pair in the middle.

    Both timestamps are forced equal on two rows, because that is the only state
    in which the third cursor field earns its place. A tie in ``occurred_at``
    alone does not catch it — ``created_at`` still breaks it — which is how a
    two-field cursor passes a weaker version of this test and then drops a row
    in production.
    """
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid = uuid4()
        _register(backend, pid)
        plane.project_config.save_draft(
            pid, name="x", codename="x", config={}, create_if_absent=True
        )
        base = datetime(2026, 7, 30, 12, 0, 0, tzinfo=UTC)
        stamps = [
            base,
            base + timedelta(seconds=1),
            base + timedelta(seconds=2),
            base + timedelta(seconds=2),  # tied occurred_at with the previous
            base + timedelta(seconds=3),
        ]
        records = [
            _record(plane, pid, envelope=_envelope(occurred_at=at)) for at in stamps
        ]
        expected = {r.id for r in records}
        # ``created_at`` is stamped at insert, so separate calls never tie. Force
        # the tie so the pair differs ONLY by id — the fixture, not production.
        plane._con.execute(  # noqa: SLF001 — constructing a tied state
            "UPDATE incidents SET created_at = ? WHERE id IN (?, ?)",
            [to_timestamp_text(base), records[2].id, records[3].id],
        )

        seen: list[str] = []
        token: str | None = None
        for _ in range(5):  # bounded so a paging bug fails instead of hanging
            params = {"limit": 2}
            if token is not None:
                params["page_token"] = token  # type: ignore[assignment]
            body = client.get(f"/api/v1/projects/{pid}/incidents", params=params).json()
            seen.extend(i["id"] for i in body["items"])
            token = body["next_page_token"]
            if token is None:
                break

        assert token is None, "paging did not terminate"
        assert len(seen) == len(set(seen)), "a row was returned on two pages"
        assert set(seen) == expected, "a row was skipped at a page boundary"


def test_bad_and_stale_cursors_surface_the_documented_codes(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid = uuid4()
        _register(backend, pid)
        plane.project_config.save_draft(
            pid, name="x", codename="x", config={}, create_if_absent=True
        )
        url = f"/api/v1/projects/{pid}/incidents"

        garbage = client.get(url, params={"page_token": "not-a-cursor"})
        assert garbage.status_code == 400
        assert garbage.json()["code"] == "invalid_cursor"

        old = client.get(url, params={"page_token": "v0.abcd"})
        assert old.status_code == 400
        assert old.json()["code"] == "cursor_version_unsupported"

        # Well-formed v1 token that is not an incident keyset — must not 500.
        wrong_shape = client.get(url, params={"page_token": "v1.eyJhIjoxfQ"})
        assert wrong_shape.status_code == 400
        assert wrong_shape.json()["code"] == "invalid_cursor"


def test_unknown_incident_is_404(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        client, _plane = _app(backend, tmp_path)
        assert client.get(f"/api/v1/incidents/{uuid4()}").status_code == 404


def test_no_route_serves_the_raw_worker_log(tmp_path: Path) -> None:
    """This API has no authentication of any kind. The incident references the
    diagnostics DIRECTORY so an operator can find it on disk; serving the
    unredacted native log over HTTP would publish it to anyone who can reach the
    host."""
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend, control_plane=make_control_plane(tmp_path))
        paths = {getattr(r, "path", "") for r in app.routes}
        assert not any("log" in p for p in paths)


def test_a_runs_incidents_page_like_a_projects(tmp_path: Path) -> None:
    """The run list answered every incident in one envelope whose
    ``next_page_token`` was always null; it now pages on the same keyset."""
    with duckdb_backend(tmp_path) as backend:
        client, plane = _app(backend, tmp_path)
        pid, phase, _tid = _seed_failed_phase(plane)
        base = datetime(2026, 7, 30, 12, 0, 0, tzinfo=UTC)
        for n in range(4):
            _record(
                plane,
                pid,
                run_id=phase.id,
                envelope=_envelope(occurred_at=base + timedelta(seconds=n)),
            )
        expected = [r.id for r in plane.incident.list_for_run(phase.id)]
        assert len(expected) == 5

        pages = walk_pages(client, f"/api/v1/runs/{phase.id}/incidents", {"limit": 2})

        assert [len(page) for page in pages] == [2, 2, 1]
        assert [i["id"] for page in pages for i in page] == expected
        too_many = client.get(
            f"/api/v1/runs/{phase.id}/incidents", params={"limit": 201}
        )
        assert too_many.status_code == 400
