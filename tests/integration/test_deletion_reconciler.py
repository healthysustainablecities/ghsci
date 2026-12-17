"""Tier 4 — ``DeletionReconciler`` and its place in the lifespan.

Two properties are load-bearing and easy to regress:

* deletion runs on its **own** lifespan task, not inside
  ``_reconcile_workflows`` — a multi-gigabyte ``rmtree`` there would delay
  workflow recovery and every slow-lane task queued behind it;
* the storage work runs in a thread, so a long stage does not stall the loop.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.api.deletion_service import DeletionReconciler, ProjectDeletionService
from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project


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


@pytest.fixture
def control(deployment: DeploymentConfig) -> Iterator[SqliteControlPlane]:
    plane = SqliteControlPlane.for_deployment(deployment)
    try:
        yield plane
    finally:
        plane.close()


def _reconciler(
    backend: DuckdbBackend, control: SqliteControlPlane, *, boot_id: str = "boot-a"
) -> tuple[ProjectDeletionService, DeletionReconciler]:
    service = ProjectDeletionService(
        backend=backend, control_plane=control, boot_id=boot_id
    )
    return service, DeletionReconciler(
        projects=service, ledger=control.project_deletion, boot_id=boot_id
    )


def _seed_project(backend: DuckdbBackend, control: SqliteControlPlane):
    pid = uuid4()
    cfg = make_project_config()
    seed_project(control.project_config, pid, cfg)
    control.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
    backend.open_project_backend(pid)
    return pid


@pytest.mark.integration
def test_reconciler_advances_one_stage_per_pass_to_completion(
    backend: DuckdbBackend, control: SqliteControlPlane, tmp_path: Path
) -> None:
    """One durable stage per pass: whatever happens next — a crash, a kill, a
    shutdown — the recorded stage is one that actually completed."""

    service, reconciler = _reconciler(backend, control)
    pid = _seed_project(backend, control)
    project_dir = tmp_path / "projects" / str(pid)
    operation = service.request_deletion(str(pid))

    stages = []
    while reconciler.run_once():
        current = control.project_deletion.get_deletion(operation.id)
        assert current is not None
        stages.append(current.stage)

    assert stages == [
        "global_records",
        "storage",
        "directory",
        "control_records",
        "verified",
        "done",
    ]
    assert backend.verify_project_absent(pid) == []
    assert not project_dir.exists()
    assert reconciler.run_once() is False, "a completed operation is not re-claimed"

    # No foreign key to ``projects``: a CASCADE would destroy the operation during
    # the very stage that deletes the mirror, and the status resource has to stay
    # readable after the project is gone.
    survivor = control.project_deletion.get_deletion(operation.id)
    assert survivor is not None
    assert survivor.stage == "done"
    assert survivor.project_id == str(pid)


@pytest.mark.integration
def test_startup_releases_claims_left_by_a_dead_boot(
    backend: DuckdbBackend, control: SqliteControlPlane
) -> None:
    """A claim held by a process that no longer exists would wedge its
    operation forever — nothing else ever clears it."""

    service, _ = _reconciler(backend, control)
    operation = service.request_deletion(str(_seed_project(backend, control)))
    assert control.project_deletion.claim(
        operation.id, token="dead", boot_id="boot-gone", now=datetime.now(UTC)
    )

    _, fresh = _reconciler(backend, control, boot_id="boot-new")
    assert fresh.on_startup() == 1
    assert fresh.run_once() is True, "the recovered operation is claimable again"


@pytest.mark.integration
def test_deletion_is_a_separate_lifespan_task_from_workflow_reconciliation(
    tmp_path: Path,
) -> None:
    """Structural guard against folding deletion back into the workflow loop.

    That loop awaits workflow reconciliation, cache maintenance and the auth
    sweep in sequence, so a slow ``rmtree`` inside it would delay all three.
    """

    import inspect

    from ghsci.api import lifespan

    # The lifespan is built for the deployment factory
    # (`create_app_from_deployment`); `create_app` runs no background
    # reconciliation at all.
    source = inspect.getsource(lifespan.build_lifespan)
    assert 'name="deletion-reconciliation"' in source
    assert 'name="workflow-reconciliation"' in source
    # The deletion pass must not be reachable from inside the workflow loop.
    workflow_loop = source.split("async def _reconcile_workflows")[1].split(
        "async def _reconcile_deletions"
    )[0]
    assert "deletion" not in workflow_loop.lower()
