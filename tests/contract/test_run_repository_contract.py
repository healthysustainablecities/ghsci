"""Tier 3 — ``RunRepository.latest_succeeded`` contract (both backends).

``latest_succeeded`` identifies the run that produced the live data (newest
``succeeded``/``partial_success``); the Explore manifest uses its snapshot's
``config_hash`` to decide map freshness. Parametrized over the registered storage backends
per the M2 architecture rule.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support.backends import open_backend


@pytest.fixture
def backend(backend_kind: str, tmp_path: Any) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield b


def _seed_project(backend: Any) -> tuple[ProjectId, Any]:
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    return pid, snap


def _run(
    backend: Any,
    pid: ProjectId,
    snap_id: Any,
    status: str,
    *,
    kind: str = "data_preparation",
) -> Any:
    """Open a run and drive it to ``status`` (pending/running/terminal)."""
    row = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap_id,
        kind=kind,
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    if status == "pending":
        return row
    backend.run.mark_run_running(row.id, started_at=datetime.now(UTC))
    if status == "running":
        return row
    return backend.run.complete_run(
        row.id, status=status, completed_at=datetime.now(UTC), error=None
    )


@pytest.mark.contract
def test_latest_succeeded_none_when_no_succeeded_run(backend: Any) -> None:
    pid, snap = _seed_project(backend)
    assert backend.run.latest_succeeded(pid) is None
    # A failed run + an in-flight run still yield None.
    _run(backend, pid, snap.id, "failed")
    _run(backend, pid, snap.id, "pending")
    assert backend.run.latest_succeeded(pid) is None


@pytest.mark.contract
def test_latest_succeeded_ignores_failed_and_in_flight(backend: Any) -> None:
    pid, snap = _seed_project(backend)
    good = _run(backend, pid, snap.id, "succeeded")
    _run(backend, pid, snap.id, "failed")
    _run(backend, pid, snap.id, "running")
    latest = backend.run.latest_succeeded(pid)
    assert latest is not None
    assert latest.id == good.id


@pytest.mark.contract
def test_latest_succeeded_counts_partial_and_returns_newest(backend: Any) -> None:
    pid, snap = _seed_project(backend)
    _run(backend, pid, snap.id, "succeeded")
    newest = _run(backend, pid, snap.id, "partial_success")
    latest = backend.run.latest_succeeded(pid)
    assert latest is not None
    assert latest.id == newest.id


@pytest.mark.contract
def test_latest_succeeded_kind_filter(backend: Any) -> None:
    """``kind="data_preparation"`` must ignore newer succeeded runs of other kinds —
    the Explore freshness check reads the newest **ingest**, so a later
    indicator_computation success must not shadow it."""
    pid, snap = _seed_project(backend)
    ingest = _run(backend, pid, snap.id, "succeeded")
    newer_indicator = _run(
        backend, pid, snap.id, "succeeded", kind="indicator_computation"
    )

    unfiltered = backend.run.latest_succeeded(pid)
    assert unfiltered is not None
    assert unfiltered.id == newer_indicator.id

    filtered = backend.run.latest_succeeded(pid, kind="data_preparation")
    assert filtered is not None
    assert filtered.id == ingest.id

    only_indicator = backend.run.latest_succeeded(pid, kind="indicator_computation")
    assert only_indicator is not None
    assert only_indicator.id == newer_indicator.id


@pytest.mark.contract
def test_list_for_project_kind_filter(backend: Any) -> None:
    """``list_for_project(kind=...)`` returns only that kind, newest-first —
    a failed indicator_computation run must not surface as the latest apply run
    in the Explore ``data_state`` computation."""
    pid, snap = _seed_project(backend)
    apply_run = _run(backend, pid, snap.id, "succeeded")
    failed_indicator = _run(
        backend, pid, snap.id, "failed", kind="indicator_computation"
    )

    all_runs = backend.run.list_for_project(pid)
    assert [r.id for r in all_runs] == [failed_indicator.id, apply_run.id]

    apply_only = backend.run.list_for_project(pid, kind="data_preparation")
    assert [r.id for r in apply_only] == [apply_run.id]

    indicator_computation = backend.run.list_for_project(
        pid, limit=1, kind="indicator_computation"
    )
    assert [r.id for r in indicator_computation] == [failed_indicator.id]


# ---- terminal-state guards (runs and tasks) -------------------------
#
# Terminal states are terminal on BOTH engines: a late writer cannot
# overwrite a settled result, and repeating the SAME terminal status is the
# crashed completer's idempotent retry. The concurrent lost-update proof
# lives in tests/integration/test_postgres_orchestration_guards.py; these
# are the sequential port semantics.


@pytest.mark.contract
def test_a_settled_run_refuses_a_different_terminal_status(backend: Any) -> None:
    from ghsci.storage.errors import PreconditionFailedError

    pid, snap = _seed_project(backend)
    run = _run(backend, pid, snap.id, "succeeded")
    with pytest.raises(PreconditionFailedError):
        backend.run.complete_run(
            run.id, status="failed", completed_at=datetime.now(UTC), error="late"
        )
    assert backend.run.get(run.id).status == "succeeded"


@pytest.mark.contract
def test_repeating_the_same_run_completion_is_idempotent(backend: Any) -> None:
    pid, snap = _seed_project(backend)
    run = _run(backend, pid, snap.id, "failed")
    again = backend.run.complete_run(
        run.id, status="failed", completed_at=datetime.now(UTC), error="retry"
    )
    assert again.status == "failed"


@pytest.mark.contract
def test_a_completed_run_cannot_restart(backend: Any) -> None:
    from ghsci.storage.errors import PreconditionFailedError

    pid, snap = _seed_project(backend)
    run = _run(backend, pid, snap.id, "cancelled")
    with pytest.raises(PreconditionFailedError):
        backend.run.mark_run_running(run.id, started_at=datetime.now(UTC))
    # ...while re-marking an already-running run is the idempotent retry.
    live = _run(backend, pid, snap.id, "running")
    marked = backend.run.mark_run_running(live.id, started_at=datetime.now(UTC))
    assert marked.status == "running"


@pytest.mark.contract
def test_a_settled_task_refuses_a_different_terminal_status(backend: Any) -> None:
    from ghsci.storage.errors import PreconditionFailedError
    from ghsci.storage.ids import TaskId
    from ghsci.storage.interfaces.task import TaskWrite

    pid, snap = _seed_project(backend)
    run = _run(backend, pid, snap.id, "running")
    [task] = backend.task.bulk_insert_tasks(
        [TaskWrite(id=TaskId(uuid4()), run_id=run.id, kind="loader_step", node_ref="a")]
    )
    backend.task.complete_task(
        task.id, status="cancelled", completed_at=datetime.now(UTC)
    )
    with pytest.raises(PreconditionFailedError):
        backend.task.complete_task(
            task.id, status="succeeded", completed_at=datetime.now(UTC)
        )
    assert backend.task.get(task.id).status == "cancelled"
    # The SAME terminal status repeats as idempotent success.
    again = backend.task.complete_task(
        task.id, status="cancelled", completed_at=datetime.now(UTC)
    )
    assert again.status == "cancelled"
