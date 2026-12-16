"""A Postgres project deletion parks while the plane still runs a workflow.

The DuckDB claim is a `flock` on the project database file; under ADR 0008 D1
there is no file, so what says "busy" on Postgres is the control plane: a
non-terminal workflow for the project. The deletion service checks it before
`global_records`, so the deletion parks (`blocked`) instead of racing it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests._support.control_plane import seed_project

pytest.importorskip("psycopg", reason="the server extra is not installed")

from ghsci.api.deletion_service import ProjectDeletionService  # noqa: E402
from ghsci.storage.ids import ProjectId, new_row_id  # noqa: E402
from ghsci.storage.sqlite.backend import SqliteControlPlane  # noqa: E402
from ghsci.testing import make_project_config  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402
from tests._support.workflow_plane import open_running_phase  # noqa: E402


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[Any]:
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


@pytest.fixture
def control(tmp_path: Path) -> Iterator[SqliteControlPlane]:
    plane = SqliteControlPlane(tmp_path / "control.sqlite")
    try:
        yield plane
    finally:
        plane.close()


def test_deletion_parks_while_the_plane_has_a_running_workflow(
    backend: Any, control: SqliteControlPlane
) -> None:
    pid = ProjectId(new_row_id())
    record = seed_project(
        control.project_config,
        pid,
        make_project_config(codename=f"busy-{str(pid)[-12:]}"),
    )
    backend.project_anchor.ensure(record)
    phase = open_running_phase(control, pid, "data_preparation")
    service = ProjectDeletionService(
        backend=backend, control_plane=control, boot_id="boot-a"
    )

    operation = service.run_to_completion(str(pid))

    assert operation.error_category == "blocked"
    assert operation.stage == "pending"
    assert phase.workflow_run_id in (operation.error_message or "")
    assert control.project_config.exists_unfiltered(pid)


def test_a_finished_workflow_does_not_park_the_deletion(
    backend: Any, control: SqliteControlPlane
) -> None:
    """Only a non-terminal workflow holds the project: a succeeded one is
    history, and parking on it would park every project that ever ran."""
    from tests._support.workflow_plane import seed_completed_workflow

    pid = ProjectId(new_row_id())
    record = seed_project(
        control.project_config,
        pid,
        make_project_config(codename=f"done-{str(pid)[-12:]}"),
    )
    backend.project_anchor.ensure(record)
    seed_completed_workflow(control, str(pid))
    service = ProjectDeletionService(
        backend=backend, control_plane=control, boot_id="boot-a"
    )

    operation = service.run_to_completion(str(pid))

    assert operation.stage == "done", operation.error_message
    assert not control.project_config.exists_unfiltered(pid)


def test_a_late_anchor_write_is_healed_by_the_verified_stage(
    backend: Any, control: SqliteControlPlane
) -> None:
    """A plane write committed before the deletion, whose `anchor.ensure` runs
    after `global_records`, re-creates the Postgres anchor. `verified` must
    remove it again rather than fail on it forever."""
    pid = ProjectId(new_row_id())
    record = seed_project(
        control.project_config,
        pid,
        make_project_config(codename=f"late-{str(pid)[-12:]}"),
    )
    backend.project_anchor.ensure(record)
    service = ProjectDeletionService(
        backend=backend, control_plane=control, boot_id="boot-a"
    )
    started = service.request_and_start(str(pid))  # the online path
    assert started.stage == "global_records", started.error_message
    backend.project_anchor.ensure(record)  # the late writer

    operation = service.run_to_completion(str(pid))

    assert operation.stage == "done", operation.error_message
    with backend._connections.connection() as conn:  # noqa: SLF001
        assert (
            conn.execute("SELECT 1 FROM projects WHERE id = %s", (pid,)).fetchone()
            is None
        )
