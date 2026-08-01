"""Tier 3 — the control plane is reachable through ``StorageManager``.

The single construction seam. ``open_global_backend`` was the only way to reach
a global tier, and it is typed ``GlobalBackend`` — a protocol that still
declares ``run`` and ``task``, whose tables the workflow model supersedes.

So the control plane gets its own accessor rather than being forced through
that protocol. Making it satisfy ``GlobalBackend`` would mean implementing
``run`` and ``task`` against ``phase_runs`` and ``task_runs``: the compatibility
shim the clean start exists to avoid, and one that would have no reason to ever
be removed.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.manager import StorageManager
from ghsci.storage.sqlite.backend import SqliteControlPlane

pytestmark = pytest.mark.contract


@pytest.fixture
def manager(tmp_path: Path) -> Iterator[StorageManager]:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            }
        }
    )
    instance = StorageManager(deployment=deployment)
    try:
        yield instance
    finally:
        instance.close_control_plane()


def test_the_control_plane_is_reachable_and_migrated(
    manager: StorageManager, tmp_path: Path
) -> None:
    plane = manager.open_control_plane()

    assert isinstance(plane, SqliteControlPlane)
    assert plane.integrity_check() == []
    assert (tmp_path / "global.sqlite").exists()


def test_it_is_a_process_singleton(manager: StorageManager) -> None:
    """One writer, one connection. A second would take its own WAL lock and
    serialize against the first for no benefit."""
    assert manager.open_control_plane() is manager.open_control_plane()


def test_it_carries_the_workflow_repositories(manager: StorageManager) -> None:
    plane = manager.open_control_plane()

    assert plane.workflow is not None
    assert plane.phase_output is not None
    assert plane.workflow_event is not None


def test_it_deliberately_has_no_run_or_task_repository(
    manager: StorageManager,
) -> None:
    """The point of the separate accessor.

    ``phase_runs`` and ``task_runs`` supersede them; providing ``run``/``task``
    here would be a shim mapping the old names onto the new tables, and nothing
    would ever force its removal.
    """
    plane: Any = manager.open_control_plane()

    assert not hasattr(plane, "run")
    assert not hasattr(plane, "task")


def test_closing_releases_it_and_reopening_works(manager: StorageManager) -> None:
    """The cutover archives this file, so the connection has to be closeable
    and the WAL checkpointed."""
    first = manager.open_control_plane()
    manager.close_control_plane()

    second = manager.open_control_plane()

    assert second is not first
    assert second.integrity_check() == []


def test_the_duckdb_global_backend_is_still_reachable(
    manager: StorageManager,
) -> None:
    """Both exist while the executor migrates. The day this one has no callers
    is the day it is deleted, not quietly re-implemented."""
    backend = manager.open_global_backend()
    try:
        assert backend.run is not None
        assert backend.task is not None
    finally:
        backend.close()
