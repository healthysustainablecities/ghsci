"""Tier 4 — the apply worker waits out a database that is about to be free.

This is the reported crash. The worker's very first act is to open the project
database read-write, and it had no retry at all: any lingering hold — a
``uvicorn --reload`` overlap, the kernel a moment behind releasing DuckDB's own
lock after the API let go — killed the entire run with

    worker crashed: DbLockedError: project database at ... is locked

while publication had waited the identical conflict out for a while. The
asymmetry was the bug; these pin the fix in both directions.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb.backend import _resolve_project_path
from ghsci.storage.duckdb.worker_storage import open_project_backend_standalone
from ghsci.storage.ids import ProjectId
from ghsci.storage.project_lease import LEASE_ACQUIRE_POLICY, ProjectDbLease

pytestmark = pytest.mark.integration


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


def test_a_hold_that_clears_does_not_kill_the_run(
    deployment: DeploymentConfig,
) -> None:
    """The regression, end to end through the worker's real open path.

    Somebody else owns the database when the worker starts and lets go shortly
    after. Before the retry this raised immediately and cost the whole phase.
    """
    project_id = ProjectId(uuid4())
    path = _resolve_project_path(deployment, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)

    lease = ProjectDbLease(path, role="api")
    lease.acquire()
    releaser = threading.Timer(0.6, lease.release)
    releaser.start()
    try:
        started = time.monotonic()
        backend = open_project_backend_standalone(deployment, project_id)
        elapsed = time.monotonic() - started
    finally:
        releaser.cancel()
        lease.release()

    assert backend is not None
    assert elapsed >= 0.25, "it should have waited rather than winning immediately"
    backend.close()


def test_a_hold_that_never_clears_still_fails(
    deployment: DeploymentConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bounded on purpose.

    A hold outliving the budget is not the handover race — it is a stuck or
    orphaned process, and reporting that is far more useful than hanging on it
    forever while the UI shows a run that will never move.
    """
    from dataclasses import replace

    from ghsci.storage.duckdb import worker_storage

    # Same attempt sequence, no wall clock.
    monkeypatch.setattr(
        worker_storage,
        "LEASE_ACQUIRE_POLICY",
        replace(LEASE_ACQUIRE_POLICY, initial_delay_seconds=0.0),
    )

    project_id = ProjectId(uuid4())
    path = _resolve_project_path(deployment, project_id)
    path.parent.mkdir(parents=True, exist_ok=True)

    lease = ProjectDbLease(path, role="api")
    lease.acquire()
    try:
        from ghsci.storage.project_lease import ProjectDbBusy

        with pytest.raises(ProjectDbBusy) as caught:
            open_project_backend_standalone(deployment, project_id)
        # And it says who, so this is actionable rather than merely reported.
        assert caught.value.holder is not None
        assert caught.value.holder.pid is not None
    finally:
        lease.release()


def test_the_worker_keeps_its_lease_for_the_life_of_the_backend(
    deployment: DeploymentConfig,
) -> None:
    """The lease has to outlive the call that took it.

    It is the worker's claim on the file for the whole run; if it were released
    when ``open_project_backend_standalone`` returned, the API could re-open the
    database mid-ingest and DuckDB would refuse the worker's next statement.
    """
    from ghsci.storage.project_lease import probe

    project_id = ProjectId(uuid4())
    path = _resolve_project_path(deployment, project_id)
    backend = open_project_backend_standalone(deployment, project_id)
    try:
        holder = probe(path)
        assert holder is not None
        assert holder.role == "worker"
    finally:
        backend.close()

    assert probe(path) is None, "closing the backend must hand the file back"
