"""Tier 5 — incident + run-diagnostics HTTP contract.

The property these tests exist to defend is **survival**: incidents are the
record of why a project database died, and ``reset_project`` — the recovery
action for that very failure — deletes the ``runs`` and ``tasks`` rows while the
incidents stay. Any route that resolved a run row before answering would go
blind at exactly the moment a user needs it, so several tests here delete the run
first and then assert the endpoint still works.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.ids import ProjectId, RunId, TaskId
from ghsci.storage.interfaces.incident import FailureEnvelope, IncidentWrite
from ghsci.storage.interfaces.task import TaskWrite
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.paging import walk_pages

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


def _seed_failed_run(backend: Any) -> tuple[ProjectId, RunId, TaskId]:
    """One project, one failed run, one failed task with its own incident."""
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="test-sha"
    )
    run = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="data_preparation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="test-sha",
    )
    tid = TaskId(uuid4())
    backend.task.bulk_insert_tasks(
        [
            TaskWrite(
                id=tid,
                run_id=run.id,
                kind="loader_step",
                node_ref="derived.sample_points.derive",
                status="ready",
            )
        ]
    )
    backend.complete_task_with_incident(
        tid,
        failure=_envelope(),
        status="failed",
        completed_at=datetime.now(UTC),
        error="fatal",
    )
    backend.run.complete_run(
        run.id, status="failed", completed_at=datetime.now(UTC), error="fatal"
    )
    return pid, run.id, tid


def test_diagnostics_joins_the_incident_to_its_failed_step(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        _pid, run_id, task_id = _seed_failed_run(backend)
        client = TestClient(create_app(backend))

        body = client.get(f"/api/v1/runs/{run_id}/diagnostics").json()

        assert body["run_available"] is True
        assert body["run_status"] == "failed"
        assert body["root_incident"]["error_code"] == "db_invalidated"
        assert len(body["failed_steps"]) == 1
        step = body["failed_steps"][0]
        assert step["task_id"] == str(task_id)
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
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        backend.project_config.save_intent(pid, cfg)
        snap = backend.project_config.create_snapshot(
            pid, cfg, source="api", code_version="test-sha"
        )
        run = backend.run.open_run(
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="data_preparation",
            intent_json={},
            scenario_id=None,
            created_by="t",
            code_version="test-sha",
        )
        ids = [TaskId(uuid4()), TaskId(uuid4())]
        backend.task.bulk_insert_tasks(
            [
                TaskWrite(
                    id=tid,
                    run_id=run.id,
                    kind="loader_step",
                    node_ref=f"derived.step{index}.derive",
                    status="ready",
                )
                for index, tid in enumerate(ids)
            ]
        )
        for tid in ids:
            backend.task.complete_task(
                tid, status="failed", completed_at=datetime.now(UTC), error="crashed"
            )
        backend.complete_run_with_incident(
            run.id,
            failure=_envelope(
                error_code="worker_process_crash",
                severity="error",
                component="worker",
                database_invalidated=False,
            ),
            status="failed",
            completed_at=datetime.now(UTC),
            error="worker exited abnormally",
        )
        client = TestClient(create_app(backend))

        body = client.get(f"/api/v1/runs/{run.id}/diagnostics").json()

        assert len(body["failed_steps"]) == 2
        assert all(
            s["error_code"] == "worker_process_crash" for s in body["failed_steps"]
        )
        # The flag is what lets the UI say this once instead of twice.
        assert all(s["from_run_root"] is True for s in body["failed_steps"])


def test_a_failed_task_with_no_incident_reports_unknown(tmp_path: Path) -> None:
    """Runs recorded before incidents existed. Nothing is known about the
    database's condition, so the code is ``unknown_error`` and not retryable."""
    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        backend.project_config.save_intent(pid, cfg)
        snap = backend.project_config.create_snapshot(
            pid, cfg, source="api", code_version="test-sha"
        )
        run = backend.run.open_run(
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="data_preparation",
            intent_json={},
            scenario_id=None,
            created_by="t",
            code_version="test-sha",
        )
        tid = TaskId(uuid4())
        backend.task.bulk_insert_tasks(
            [
                TaskWrite(
                    id=tid,
                    run_id=run.id,
                    kind="loader_step",
                    node_ref="derived.osm.derive",
                    status="ready",
                )
            ]
        )
        backend.task.complete_task(
            tid, status="failed", completed_at=datetime.now(UTC), error="legacy boom"
        )
        client = TestClient(create_app(backend))

        step = client.get(f"/api/v1/runs/{run.id}/diagnostics").json()["failed_steps"][
            0
        ]

        assert step["incident_id"] is None
        assert step["error_code"] == "unknown_error"
        assert step["retryable"] is False
        assert step["technical_summary"] == "legacy boom"


def test_skipped_cascade_tasks_are_not_reported_as_failures(tmp_path: Path) -> None:
    with duckdb_backend(tmp_path) as backend:
        _pid, run_id, _tid = _seed_failed_run(backend)
        skipped = TaskId(uuid4())
        backend.task.bulk_insert_tasks(
            [
                TaskWrite(
                    id=skipped,
                    run_id=run_id,
                    kind="loader_step",
                    node_ref="derived.gtfs.derive",
                    status="ready",
                )
            ]
        )
        backend.task.complete_task(
            skipped, status="skipped", completed_at=datetime.now(UTC)
        )
        client = TestClient(create_app(backend))

        body = client.get(f"/api/v1/runs/{run_id}/diagnostics").json()

        assert [s["node_ref"] for s in body["failed_steps"]] == [
            "derived.sample_points.derive"
        ]


def test_incidents_survive_reset_and_stay_reachable_without_a_run(
    tmp_path: Path,
) -> None:
    """THE reset-safety test.

    ``reset_project`` is what a user does after a fatal, and it deletes the run.
    Every route below must still answer — the incident is the only remaining
    record of what happened.
    """
    with duckdb_backend(tmp_path) as backend:
        pid, run_id, _tid = _seed_failed_run(backend)
        incident_id = backend.incident.list_for_run(str(run_id))[0].id
        client = TestClient(create_app(backend))

        assert client.post(f"/api/v1/projects/{pid}/reset").status_code == 204
        # Precondition: the run really is gone, so these are not passing by luck.
        assert client.get(f"/api/v1/runs/{run_id}").status_code == 404

        diag = client.get(f"/api/v1/runs/{run_id}/diagnostics")
        assert diag.status_code == 200
        assert diag.json()["run_available"] is False
        assert diag.json()["root_incident"]["id"] == incident_id
        assert diag.json()["failed_steps"] == []

        by_run = client.get(f"/api/v1/runs/{run_id}/incidents")
        assert by_run.status_code == 200
        assert [i["id"] for i in by_run.json()["items"]] == [incident_id]

        by_project = client.get(f"/api/v1/projects/{pid}/incidents")
        assert by_project.status_code == 200
        assert [i["id"] for i in by_project.json()["items"]] == [incident_id]

        by_id = client.get(f"/api/v1/incidents/{incident_id}")
        assert by_id.status_code == 200
        assert by_id.json()["error_code"] == "db_invalidated"


def test_project_incident_with_no_run_is_listed(tmp_path: Path) -> None:
    """Indicator pre-run failures resolve schedulability before opening a run,
    so a genuine failure there has no run to attach to at all."""
    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        backend.project_config.save_intent(pid, make_project_config())
        record = backend.incident.record(
            IncidentWrite.from_envelope(
                _envelope(error_code="db_invalidated", component="indicators"),
                project_id=str(pid),
                code_version="test-sha",
            )
        )
        client = TestClient(create_app(backend))

        items = client.get(f"/api/v1/projects/{pid}/incidents").json()["items"]

        assert [i["id"] for i in items] == [record.id]
        assert items[0]["run_id"] is None


def test_keyset_paging_neither_duplicates_nor_skips(tmp_path: Path) -> None:
    """Five incidents, pages of two, with a **fully tied** pair in the middle.

    Both timestamps are forced equal on two rows, because that is the only state
    in which the third cursor field earns its place. Mutation-checked: drop the
    ``id`` from the comparison and this test fails. A tie in ``occurred_at``
    alone does not catch it — ``created_at`` still breaks it — which is how a
    two-field cursor passes a weaker version of this test and then drops a row
    in production.
    """
    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        backend.project_config.save_intent(pid, make_project_config())
        base = datetime(2026, 7, 30, 12, 0, 0, tzinfo=UTC)
        stamps = [
            base,
            base + timedelta(seconds=1),
            base + timedelta(seconds=2),
            base + timedelta(seconds=2),  # tied occurred_at with the previous
            base + timedelta(seconds=3),
        ]
        records = [
            backend.incident.record(
                IncidentWrite.from_envelope(
                    _envelope(occurred_at=at),
                    project_id=str(pid),
                    code_version="test-sha",
                )
            )
            for at in stamps
        ]
        expected = {r.id for r in records}
        # ``created_at`` defaults to CURRENT_TIMESTAMP, which separate
        # transactions never tie. Force the tie so the pair differs ONLY by id —
        # the append-only rule is a production invariant, and this is the
        # fixture, not production.
        backend._global_con.execute(  # noqa: SLF001 — constructing a tied state
            "UPDATE incidents SET created_at = ? WHERE id IN (?::UUID, ?::UUID)",
            [base, records[2].id, records[3].id],
        )
        client = TestClient(create_app(backend))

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
        pid = ProjectId(uuid4())
        backend.project_config.save_intent(pid, make_project_config())
        client = TestClient(create_app(backend))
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
        client = TestClient(create_app(backend))
        assert client.get(f"/api/v1/incidents/{uuid4()}").status_code == 404


def test_no_route_serves_the_raw_worker_log(tmp_path: Path) -> None:
    """This API has no authentication of any kind. The incident references the
    diagnostics DIRECTORY so an operator can find it on disk; serving the
    unredacted native log over HTTP would publish it to anyone who can reach the
    host."""
    with duckdb_backend(tmp_path) as backend:
        app = create_app(backend)
        paths = {getattr(r, "path", "") for r in app.routes}
        assert not any("log" in p for p in paths)


def test_a_runs_incidents_page_like_a_projects(tmp_path: Path) -> None:
    """The run list answered every incident in one envelope whose
    ``next_page_token`` was always null; it now pages on the same keyset."""
    with duckdb_backend(tmp_path) as backend:
        pid, run_id, _tid = _seed_failed_run(backend)
        base = datetime(2026, 7, 30, 12, 0, 0, tzinfo=UTC)
        for n in range(4):
            backend.incident.record(
                IncidentWrite.from_envelope(
                    _envelope(occurred_at=base + timedelta(seconds=n)),
                    project_id=str(pid),
                    run_id=str(run_id),
                    code_version="test-sha",
                )
            )
        expected = [r.id for r in backend.incident.list_for_run(str(run_id))]
        assert len(expected) == 5
        client = TestClient(create_app(backend))

        pages = walk_pages(client, f"/api/v1/runs/{run_id}/incidents", {"limit": 2})

        assert [len(page) for page in pages] == [2, 2, 1]
        assert [i["id"] for page in pages for i in page] == expected
        too_many = client.get(f"/api/v1/runs/{run_id}/incidents", params={"limit": 201})
        assert too_many.status_code == 400
