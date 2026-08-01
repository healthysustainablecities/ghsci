"""Tier 4 — ``DuckdbBackend.delete_project`` full two-tier cascade.

Exercises the path the Memory-backed e2e cannot: the per-project DuckDB file +
directory removal, the cached-connection eviction, and the cross-tier global
cascade (tasks → runs → snapshots → project), plus the in-flight 409 guard.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import TaskId
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
)
from ghsci.storage.interfaces.task import TaskWrite
from ghsci.testing import make_project_config


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[DuckdbBackend]:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    b = DuckdbBackend(deployment)
    try:
        yield b
    finally:
        b.close()


def _seed_applied_project(backend: DuckdbBackend):
    """A project with a snapshot, a finished run + task, and an opened (so
    on-disk) per-project DB."""
    pid = uuid4()
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    run = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="data_preparation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    backend.run.complete_run(run.id, status="succeeded", completed_at=datetime.now(UTC))
    backend.task.bulk_insert_tasks(
        [TaskWrite(id=TaskId(uuid4()), run_id=run.id, kind="loader_step", node_ref="x")]
    )
    backend.open_project_backend(pid)  # materialises data/projects/<pid>/project.duckdb
    return pid


@pytest.mark.integration
def test_delete_project_removes_all_tiers_and_filesystem(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    pid = _seed_applied_project(backend)
    project_dir = tmp_path / "projects" / str(pid)
    assert project_dir.exists()
    assert pid in backend._project_backends  # noqa: SLF001 — cache assertion
    assert backend.run.list_for_project(pid)  # a run exists

    backend.delete_project(pid)

    # Global rows gone.
    with pytest.raises(UnknownProjectError):
        backend.project_config.get_project(pid)
    assert backend.project_config.list_snapshots(pid) == []
    assert backend.run.list_for_project(pid) == []
    # Cached connection evicted + on-disk dir removed.
    assert pid not in backend._project_backends  # noqa: SLF001
    assert not project_dir.exists()


@pytest.mark.integration
def test_delete_unknown_project_raises(backend: DuckdbBackend) -> None:
    with pytest.raises(UnknownProjectError):
        backend.delete_project(uuid4())


@pytest.mark.integration
def test_delete_blocked_by_in_flight_run(backend: DuckdbBackend) -> None:
    pid = uuid4()
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    # A pending (in-flight) run blocks deletion.
    backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="data_preparation",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    with pytest.raises(ProjectInUseError):
        backend.delete_project(pid)
    # The project is untouched after the guard fires.
    assert backend.project_config.get_project(pid).id == pid
