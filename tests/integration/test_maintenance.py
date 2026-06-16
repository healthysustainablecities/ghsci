"""Tier 4 — ``DuckdbBackend.reset_project`` / ``factory_reset`` + the
``maintenance_service.factory_reset`` filesystem composition.

Exercises the real two-tier + filesystem paths the Memory-backed e2e cannot:
per-project DB/artifact removal, cached-connection eviction, the in-flight 409
guards, and that a reset KEEPS config so a re-open rebuilds an empty DB.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.api import maintenance_service as svc
from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import ProjectId, TaskId
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
)
from ghsci.storage.interfaces.task import TaskWrite
from ghsci.testing import make_project_config


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )


@pytest.fixture
def backend(deployment: DeploymentConfig) -> Iterator[DuckdbBackend]:
    b = DuckdbBackend(deployment)
    try:
        yield b
    finally:
        b.close()


def _seed_applied_project(
    backend: DuckdbBackend, data_dir: Path, *, codename: str = "test"
) -> ProjectId:
    """A project with a snapshot, a finished run + task, an opened (on-disk)
    per-project DB, and a derived-artifact file. ``codename`` must be unique per
    project (``save_intent`` enforces codename uniqueness)."""
    pid = ProjectId(uuid4())
    cfg = make_project_config(codename=codename)
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    run = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    backend.run.complete_run(run.id, status="succeeded", completed_at=datetime.now(UTC))
    backend.task.bulk_insert_tasks(
        [TaskWrite(id=TaskId(uuid4()), run_id=run.id, kind="loader_step", node_ref="x")]
    )
    backend.open_project_backend(pid)  # materialises the per-project DB file
    artifact = data_dir / "artifacts" / str(pid) / "network" / "graph.bin"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_bytes(b"graph")
    return pid


@pytest.mark.integration
def test_reset_project_wipes_data_but_keeps_config(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    pid = _seed_applied_project(backend, tmp_path)
    project_dir = tmp_path / "projects" / str(pid)
    artifact_dir = tmp_path / "artifacts" / str(pid)
    assert project_dir.exists() and artifact_dir.exists()
    snap_id = backend.project_config.list_snapshots(pid)[0].id

    backend.reset_project(pid)

    # Identity KEPT: project row, draft/snapshots survive.
    assert backend.project_config.get_project(pid).id == pid
    assert [s.id for s in backend.project_config.list_snapshots(pid)] == [snap_id]
    # Data GONE: runs/tasks cleared, per-project DB + artifacts removed, cache evicted.
    assert backend.run.list_for_project(pid) == []
    assert pid not in backend._project_backends  # noqa: SLF001
    assert not project_dir.exists()
    assert not artifact_dir.exists()
    # Re-open rebuilds an empty, migrated DB (no features remain).
    reopened = backend.open_project_backend(pid)
    assert reopened.feature.list_current_features() == []


@pytest.mark.integration
def test_reset_unknown_project_raises(backend: DuckdbBackend) -> None:
    with pytest.raises(UnknownProjectError):
        backend.reset_project(ProjectId(uuid4()))


@pytest.mark.integration
def test_reset_blocked_by_in_flight_run(backend: DuckdbBackend) -> None:
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    with pytest.raises(ProjectInUseError):
        backend.reset_project(pid)
    assert backend.project_config.get_project(pid).id == pid


@pytest.mark.integration
def test_factory_reset_deletes_all_projects_and_clears_fs(
    backend: DuckdbBackend, deployment: DeploymentConfig, tmp_path: Path
) -> None:
    pid_a = _seed_applied_project(backend, tmp_path, codename="alpha")
    pid_b = _seed_applied_project(backend, tmp_path, codename="beta")
    # A cross-project download to prove the service clears it too.
    dl = Path(deployment.cache.dir) / "osm" / "extract.bin"
    dl.parent.mkdir(parents=True, exist_ok=True)
    dl.write_bytes(b"osm")
    assert len(backend.project_config.list_projects()) == 2

    svc.factory_reset(backend, deployment)

    assert backend.project_config.list_projects() == []
    for pid in (pid_a, pid_b):
        with pytest.raises(UnknownProjectError):
            backend.project_config.get_project(pid)
        assert not (tmp_path / "projects" / str(pid)).exists()
    # Download cache emptied (root preserved).
    assert list(Path(deployment.cache.dir).iterdir()) == []


@pytest.mark.integration
def test_factory_reset_blocked_by_in_flight_run(
    backend: DuckdbBackend, deployment: DeploymentConfig, tmp_path: Path
) -> None:
    pid = ProjectId(uuid4())
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="t",
        code_version="t",
    )
    dl = Path(deployment.cache.dir) / "osm" / "extract.bin"
    dl.parent.mkdir(parents=True, exist_ok=True)
    dl.write_bytes(b"osm")

    with pytest.raises(ProjectInUseError):
        svc.factory_reset(backend, deployment)
    # Guard fired BEFORE any deletion or fs clear.
    assert backend.project_config.get_project(pid).id == pid
    assert dl.exists()
