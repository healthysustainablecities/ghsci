"""Tier 4 — ``DuckdbBackend``'s resumable deletion primitives.

Exercises the path the Memory-backed e2e cannot: the per-project DuckDB file +
directory removal, the cached-connection eviction, the global tier's manifest
row, plus the in-flight 409 guard. The project itself lives in the control
plane; the backend holds only its data (spec D5).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.duckdb.backend import _resolve_project_path
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectInUseError
from ghsci.storage.project_lease import ProjectDbLease
from tests._support.workflow_plane import attach_workflow_plane, make_control_plane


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


def _seed_applied_project(backend: DuckdbBackend):
    """A project's opened (so on-disk) per-project DB and its manifest row."""
    pid = ProjectId(uuid4())
    backend.open_project_backend(pid)  # materialises data/projects/<pid>/project.duckdb
    backend.project_layers_manifest.put(
        project_id=pid, version="v1", manifest_json={"version": "v1"}
    )
    return pid


def _delete(backend: DuckdbBackend, pid: ProjectId) -> None:
    """The backend half of the deletion service's stages, in order."""
    with backend.exclusive_project_files(pid):
        backend.delete_project_records_if_present(pid)
        backend.remove_project_storage_if_present(pid)
    backend.remove_project_directory_if_present(pid)


@pytest.mark.integration
def test_the_deletion_primitives_remove_all_tiers_and_filesystem(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    pid = _seed_applied_project(backend)
    project_dir = tmp_path / "projects" / str(pid)
    assert project_dir.exists()
    assert pid in backend._project_backends  # noqa: SLF001 — cache assertion

    _delete(backend, pid)

    # The global tier's row gone.
    assert backend.project_layers_manifest.get(pid) is None
    # Cached connection evicted + on-disk dir removed — including the two flock
    # sidecars, which the wipe deliberately leaves behind (unlinking a file we
    # are holding an flock on leaves it locking an unnamed inode) and the caller
    # removes once it has released them.
    assert pid not in backend._project_backends  # noqa: SLF001
    assert not project_dir.exists()


@pytest.mark.integration
def test_delete_refused_while_another_process_owns_the_project_db(
    backend: DuckdbBackend, deployment: DeploymentConfig
) -> None:
    """A held ownership lease refuses the wipe — the guard that actually fires.

    This replaces a test that fabricated a ``pending`` row in the legacy
    ``runs`` table. Nothing has written that table since the workflow cutover,
    so the state it asserted on was unreachable in production while a *real*
    apply worker — which takes this lease and writes no run row — went
    undetected. ``flock`` is per open file description, so acquiring it in this
    process is a faithful stand-in for the worker holding it in another (see
    ``tests/unit/storage/test_project_lease.py``).
    """
    pid = ProjectId(uuid4())
    backend.project_layers_manifest.put(
        project_id=pid, version="v1", manifest_json={"version": "v1"}
    )

    held = ProjectDbLease(_resolve_project_path(deployment, pid), role="worker")
    held.acquire()
    try:
        with pytest.raises(ProjectInUseError) as caught:
            _delete(backend, pid)
    finally:
        held.release()
    # The 409 names the holder rather than claiming "a run is in progress".
    assert f"PID {os.getpid()}" in caught.value.reason
    # Once the owner lets go, the same delete succeeds.
    _delete(backend, pid)
    assert backend.project_layers_manifest.get(pid) is None


@pytest.mark.integration
def test_primitives_resume_after_the_global_row_is_gone(
    backend: DuckdbBackend, tmp_path: Path
) -> None:
    """A crash after the first stage leaves the files on disk; the resumable
    primitives treat "already gone" as done and finish the job, which is what
    makes a durable stage ledger meaningful."""

    pid = _seed_applied_project(backend)
    project_dir = tmp_path / "projects" / str(pid)
    assert project_dir.exists()

    # Stage 1 only, then "crash".
    with backend.exclusive_project_files(pid):
        assert backend.delete_project_records_if_present(pid) is True

    assert project_dir.exists(), "the files a resume must still remove"
    assert backend.verify_project_absent(pid) == ["project directory"]

    # Resume: every stage re-runs, absent targets included.
    with backend.exclusive_project_files(pid):
        assert backend.delete_project_records_if_present(pid) is False
        backend.remove_project_storage_if_present(pid)
    backend.remove_project_directory_if_present(pid)

    assert backend.verify_project_absent(pid) == []
    assert not project_dir.exists()


@pytest.mark.integration
def test_primitives_are_no_ops_on_a_project_that_never_existed(
    backend: DuckdbBackend,
) -> None:
    unknown = ProjectId(uuid4())

    assert backend.delete_project_records_if_present(unknown) is False
    backend.remove_project_storage_if_present(unknown)
    backend.remove_project_directory_if_present(unknown)

    assert backend.verify_project_absent(unknown) == []


def test_delete_refuses_the_seeded_example_but_not_a_users_copy(
    backend: DuckdbBackend,
    tmp_path: Path,
) -> None:
    """The guard keys on OWNERSHIP, not on the codename.

    Both rows carry ``las-palmas``: the unowned one the startup reconcile
    maintains, and the copy an account got from ``ensure_builtin_example``.
    Keying on the codename alone would protect both, and the user could not
    delete their own project.
    """
    from fastapi.testclient import TestClient

    from ghsci.api.app import create_app
    from ghsci.api.builtin_examples import (
        ensure_builtin_example,
        reconcile_builtin_examples,
    )
    from ghsci.settings.examples import LAS_PALMAS_CODENAME

    plane = make_control_plane(tmp_path)
    reconcile_builtin_examples(backend, plane, backend.project_anchor)
    owner = str(uuid4())
    ensure_builtin_example(plane, backend.project_anchor, owner)

    projects = [
        p
        for p in plane.project_config.list_projects()
        if p.codename == LAS_PALMAS_CODENAME
    ]
    seeded = next(p for p in projects if p.owner_id is None)
    copy = next(p for p in projects if p.owner_id == owner)

    client = TestClient(attach_workflow_plane(create_app(backend, control_plane=plane)))
    refused = client.delete(f"/api/v1/projects/{seeded.id}")
    assert refused.status_code == 403

    allowed = client.delete(f"/api/v1/projects/{copy.id}")
    assert allowed.status_code == 202
