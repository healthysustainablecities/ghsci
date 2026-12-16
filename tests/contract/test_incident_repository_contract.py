"""Tier 3 — ``IncidentRepository`` contract (the SQLite control plane).

New coverage. Incidents had **no** contract file before ADR 0003 §6.3: the port
was exercised only end-to-end through ``tests/e2e/test_incidents_endpoints.py``,
so the three behaviours the workflow engine is about to depend on — idempotent
record, keyset paging, and the three-tier ``root_for_run`` — were never pinned
at the repository boundary on any plane.

The engine consumes ``retryable`` to classify failures (ADR 0003 §17) rather
than maintaining a parallel taxonomy, so a drift here would silently change
retry behaviour.

Only the control plane records incidents; the global DuckDB and Postgres
incident repositories were removed with the run/task ledger.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.incident import IncidentWrite
from ghsci.storage.sqlite.backend import SqliteControlPlane

_T0 = datetime(2026, 8, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def project(plane: SqliteControlPlane) -> ProjectId:
    pid = ProjectId(uuid4())
    plane.project_config.save_draft(
        pid,
        name="Incident Host",
        codename="incident-host",
        config={},
        create_if_absent=True,
    )
    return pid


def _incident(
    project_id: ProjectId,
    *,
    incident_id: str | None = None,
    run_id: str | None = None,
    task_id: str | None = None,
    severity: str = "error",
    occurred_at: datetime = _T0,
    retryable: bool = False,
) -> IncidentWrite:
    return IncidentWrite(
        id=incident_id or str(uuid4()),
        project_id=str(project_id),
        run_id=run_id,
        task_id=task_id,
        occurred_at=occurred_at,
        severity=severity,  # type: ignore[arg-type]
        error_code="loader_failed",
        component="loader.sample_point",
        operation="execute",
        user_message="Sample points could not be generated.",
        technical_summary="rustworkx raised on an empty graph",
        retryable=retryable,
        database_invalidated=False,
        code_version="abc123/0.1.0",
        runtime_versions={"duckdb": "1.5.5"},
        diagnostic_context={"role": "sample_point"},
    )


@pytest.mark.contract
def test_record_round_trips_every_field(
    plane: SqliteControlPlane, project: ProjectId
) -> None:
    written = plane.incident.record(_incident(project, retryable=True))
    got = plane.incident.get(written.id)

    assert got.project_id == str(project)
    assert got.severity == "error"
    assert got.retryable is True
    assert got.database_invalidated is False
    assert got.occurred_at == _T0
    # The JSON columns survive as structures, not as strings.
    assert got.runtime_versions == {"duckdb": "1.5.5"}
    assert got.diagnostic_context == {"role": "sample_point"}


@pytest.mark.contract
def test_record_is_idempotent_on_id(
    plane: SqliteControlPlane, project: ProjectId
) -> None:
    """A replayed worker IPC event must not write a second row.

    The id is minted by whoever caught the failure, inside the apply worker, so
    the parent can and does replay it.
    """
    incident = _incident(project, incident_id=str(uuid4()))
    plane.incident.record(incident)
    plane.incident.record(incident)

    assert len(plane.incident.list_for_project(str(project))) == 1


@pytest.mark.contract
def test_get_unknown_raises(plane: SqliteControlPlane) -> None:
    with pytest.raises(NotFoundError):
        plane.incident.get(str(uuid4()))


@pytest.mark.contract
def test_list_for_run_is_newest_first(
    plane: SqliteControlPlane, project: ProjectId
) -> None:
    run_id = str(uuid4())
    for offset in (0, 1, 2):
        plane.incident.record(
            _incident(
                project, run_id=run_id, occurred_at=_T0 + timedelta(minutes=offset)
            )
        )
    got = plane.incident.list_for_run(run_id)

    assert [i.occurred_at for i in got] == [
        _T0 + timedelta(minutes=2),
        _T0 + timedelta(minutes=1),
        _T0,
    ]


@pytest.mark.contract
def test_list_for_project_pages_without_gap_or_repeat(
    plane: SqliteControlPlane, project: ProjectId
) -> None:
    """Keyset paging on ``(occurred_at, created_at, id)``.

    All five share one ``occurred_at`` on purpose: two keys are not total, and a
    boundary that cannot order its rows deterministically either duplicates or
    skips one.
    """
    for _ in range(5):
        plane.incident.record(_incident(project))

    first = plane.incident.list_for_project(str(project), limit=2)
    assert len(first) == 2

    cursor = (first[-1].occurred_at, first[-1].created_at, first[-1].id)
    second = plane.incident.list_for_project(str(project), limit=2, before=cursor)
    assert len(second) == 2

    seen = [i.id for i in first + second]
    assert len(set(seen)) == 4, "keyset page boundary duplicated a row"


@pytest.mark.contract
def test_root_for_run_prefers_earliest_fatal(
    plane: SqliteControlPlane, project: ProjectId
) -> None:
    run_id = str(uuid4())
    plane.incident.record(
        _incident(project, run_id=run_id, task_id=str(uuid4()), occurred_at=_T0)
    )
    fatal = plane.incident.record(
        _incident(
            project,
            run_id=run_id,
            task_id=str(uuid4()),
            severity="fatal",
            occurred_at=_T0 + timedelta(minutes=1),
        )
    )
    root = plane.incident.root_for_run(run_id)

    assert root is not None
    assert root.id == fatal.id, "a fatal outranks an earlier error"


@pytest.mark.contract
def test_root_for_run_falls_back_to_run_scoped_then_task_scoped(
    plane: SqliteControlPlane, project: ProjectId
) -> None:
    """A failed run does not always contain a fatal.

    Preparation failures, project-open errors and worker crashes all produce
    runs whose incidents are every one of them ``error``.
    """
    run_id = str(uuid4())
    task_scoped = plane.incident.record(
        _incident(project, run_id=run_id, task_id=str(uuid4()), occurred_at=_T0)
    )
    assert plane.incident.root_for_run(run_id).id == task_scoped.id

    run_scoped = plane.incident.record(
        _incident(project, run_id=run_id, occurred_at=_T0 + timedelta(minutes=1))
    )
    root = plane.incident.root_for_run(run_id)
    assert root is not None
    assert root.id == run_scoped.id, "run-scoped outranks a task-scoped error"


@pytest.mark.contract
def test_root_for_run_none_when_run_has_no_incidents(plane: SqliteControlPlane) -> None:
    assert plane.incident.root_for_run(str(uuid4())) is None


@pytest.mark.contract
def test_delete_for_project_is_scoped(
    plane: SqliteControlPlane, project: ProjectId
) -> None:
    other = ProjectId(uuid4())
    plane.project_config.save_draft(
        other,
        name="Other",
        codename="other-host",
        config={},
        create_if_absent=True,
    )
    plane.incident.record(_incident(project))
    plane.incident.record(_incident(other))

    deleted = plane.incident.delete_for_project(str(project))

    assert deleted == 1
    assert plane.incident.list_for_project(str(project)) == []
    assert len(plane.incident.list_for_project(str(other))) == 1
