"""The Postgres deletion claim refuses on evidence of a live launcher.

The DuckDB claim is a `flock` on the project database file; under ADR 0008 D1
there is no file, so `exclusive_project_files` consults the same witness
`reconcile_orphaned` does — a non-terminal run whose launcher's advisory lock is
still granted in `pg_locks`. That is engine machinery (the advisory lock lives
on the backend's dedicated liveness connection), so this is an integration test
rather than a contract case.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.storage.ids import ProjectId, new_row_id  # noqa: E402
from ghsci.storage.interfaces.project_config import ProjectInUseError  # noqa: E402
from ghsci.testing import make_project_config  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402


@pytest.fixture
def backend(tmp_path: Any) -> Iterator[Any]:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_del_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        yield handle
    finally:
        handle.drop_schemas()
        handle.close()


def _project_with_run(backend: Any) -> tuple[ProjectId, Any]:
    pid = ProjectId(new_row_id())
    config = make_project_config(codename=f"busy-{str(pid)[-12:]}")
    backend.project_config.save_intent(pid, config)
    snapshot = backend.project_config.create_snapshot(
        pid, config, source="api", code_version="ghsci/0.1.0"
    )
    run = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snapshot.id,
        kind="data_preparation",
        intent_json={"reason": "test"},
        scenario_id=None,
        created_by="tester",
        code_version="ghsci/0.1.0",
    )
    return pid, run


def test_a_pending_run_with_a_live_launcher_parks_the_claim(backend: Any) -> None:
    """`open_run` stamps this backend's own `launcher_lock_key`, and the
    backend's liveness connection holds that advisory lock — exactly the
    situation of a project whose launcher process is alive."""
    pid, run = _project_with_run(backend)
    with pytest.raises(ProjectInUseError) as exc:
        with backend.exclusive_project_files(pid):
            pass
    assert str(run.id) in exc.value.reason


def test_a_terminal_run_releases_the_claim(backend: Any) -> None:
    pid, run = _project_with_run(backend)
    backend.run.complete_run(run.id, status="failed", completed_at=datetime.now(UTC))
    with backend.exclusive_project_files(pid):
        pass  # yields: no non-terminal run remains


def test_a_dead_launcher_releases_the_claim(backend: Any) -> None:
    """A non-terminal run whose launcher lock nobody holds is orphaned, not
    busy — deletion must not park forever behind a crashed process."""
    pid, run = _project_with_run(backend)
    with backend._connections.connection() as conn:  # noqa: SLF001 - test rig
        conn.execute(
            "UPDATE runs SET launcher_lock_key = 424242 WHERE id = %s",
            (run.id,),
        )
    with backend.exclusive_project_files(pid):
        pass  # yields: lock 424242 is granted to nobody
