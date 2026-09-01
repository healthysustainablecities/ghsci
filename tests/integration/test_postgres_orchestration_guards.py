"""Concurrent late-writer proof for the terminal-state guards.

The contract tier pins the sequential semantics (refusal + same-terminal
idempotency) on both engines; this drives real concurrent completers at the
Postgres adapter, where the guard is the UPDATE's WHERE clause rather than a
read-check-write — exactly one of N racing completers with DIFFERENT terminal
statuses may win, and the row holds the winner's status afterwards.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.storage.errors import PreconditionFailedError  # noqa: E402
from ghsci.storage.ids import ProjectId, TaskId, new_row_id  # noqa: E402
from ghsci.storage.interfaces.task import TaskWrite  # noqa: E402
from ghsci.testing import make_project_config  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402

_N = 6


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_guard_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema, max_size=_N)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _running_task(backend: Any) -> Any:
    pid = ProjectId(new_row_id())
    config = make_project_config(codename=f"guard-{str(pid)[-12:]}")
    backend.project_config.save_intent(pid, config)
    snapshot = backend.project_config.create_snapshot(
        pid, config, source="api", code_version="t"
    )
    run = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snapshot.id,
        kind="data_preparation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    backend.run.mark_run_running(run.id, started_at=datetime.now(UTC))
    [task] = backend.task.bulk_insert_tasks(
        [TaskWrite(id=TaskId(uuid4()), run_id=run.id, kind="loader_step", node_ref="n")]
    )
    backend.task.mark_task_running(task.id, started_at=datetime.now(UTC))
    return run, task


def test_exactly_one_of_n_racing_task_completers_wins(backend: Any) -> None:
    _, task = _running_task(backend)
    statuses = ["succeeded", "failed", "cancelled"] * 2

    def complete(status: str) -> str | None:
        try:
            backend.task.complete_task(
                task.id, status=status, completed_at=datetime.now(UTC)
            )
        except PreconditionFailedError:
            return None
        return status

    with ThreadPoolExecutor(max_workers=_N) as pool:
        outcomes = [s for s in pool.map(complete, statuses) if s is not None]

    final = backend.task.get(task.id).status
    # Winners are whoever wrote first plus idempotent same-status repeats —
    # every reported winner must agree with the settled row.
    assert outcomes, "someone must win"
    assert set(outcomes) == {final}


def test_exactly_one_of_n_racing_run_completers_wins(backend: Any) -> None:
    run, _ = _running_task(backend)
    statuses = ["succeeded", "failed", "cancelled"] * 2

    def complete(status: str) -> str | None:
        try:
            backend.run.complete_run(
                run.id, status=status, completed_at=datetime.now(UTC)
            )
        except PreconditionFailedError:
            return None
        return status

    with ThreadPoolExecutor(max_workers=_N) as pool:
        outcomes = [s for s in pool.map(complete, statuses) if s is not None]

    final = backend.run.get(run.id).status
    assert outcomes, "someone must win"
    assert set(outcomes) == {final}
