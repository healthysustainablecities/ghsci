"""Tier 4 — ``ProjectDeletionService``: the durable, resumable stage engine.

``test_project_deletion.py`` covers the primitives. This covers the ledger over
them: that a crash after the authoritative row is gone still finishes on
resume, that two runners cannot advance one operation, that a claim left by a
dead process is recovered, that a terminal error stops retrying, and that a
busy project parks instead of burning its retry budget.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from ghsci.api.deletion_service import MAX_ATTEMPTS, ProjectDeletionService
from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.duckdb.backend import _resolve_project_path
from ghsci.storage.project_lease import ProjectDbLease
from ghsci.storage.sqlite.backend import SqliteControlPlane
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


@pytest.fixture
def control(deployment: DeploymentConfig) -> Iterator[SqliteControlPlane]:
    plane = SqliteControlPlane.for_deployment(deployment)
    try:
        yield plane
    finally:
        plane.close()


@pytest.fixture
def service(
    backend: DuckdbBackend, control: SqliteControlPlane
) -> ProjectDeletionService:
    return ProjectDeletionService(
        backend=backend, control_plane=control, boot_id="boot-a"
    )


def _seed_project(backend: DuckdbBackend, *, open_backend: bool = True):
    """``open_backend=False`` leaves the project's lease free, so a test can
    hold it itself — ``flock`` conflicts per open file description, so this
    process opening the project is indistinguishable from a worker doing it."""

    pid = uuid4()
    cfg = make_project_config()
    backend.project_config.save_intent(pid, cfg)
    backend.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
    if open_backend:
        backend.open_project_backend(pid)  # materialises the on-disk project dir
    return pid


@pytest.mark.integration
def test_run_to_completion_deletes_everything_offline(
    service: ProjectDeletionService, backend: DuckdbBackend, tmp_path: Path
) -> None:
    """The offline front door: no API, no reconciler, one synchronous loop."""

    pid = _seed_project(backend)
    project_dir = tmp_path / "projects" / str(pid)
    assert project_dir.exists()

    operation = service.run_to_completion(str(pid))

    assert operation.stage == "done"
    assert operation.completed_at is not None
    assert backend.verify_project_absent(pid) == []
    assert not project_dir.exists()


@pytest.mark.integration
def test_repeated_requests_reuse_one_operation(
    service: ProjectDeletionService, backend: DuckdbBackend
) -> None:
    """A second DELETE while one is active returns the SAME operation. Two
    ledgers over one project would each believe they owned it."""

    pid = _seed_project(backend)

    first = service.request_deletion(str(pid))
    second = service.request_deletion(str(pid))

    assert first.id == second.id


@pytest.mark.integration
def test_resumes_after_a_crash_past_the_authoritative_row(
    service: ProjectDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    tmp_path: Path,
) -> None:
    """The whole reason the ledger exists.

    Advance one stage, then drop the runner on the floor mid-operation. The
    authoritative row is gone, so nothing is left to enumerate the remaining
    work from — only the ledger knows where to resume.
    """

    pid = _seed_project(backend)
    project_dir = tmp_path / "projects" / str(pid)

    operation = service.request_deletion(str(pid))
    token = "crashed-runner"
    assert control.project_deletion.claim(
        operation.id, token=token, boot_id="boot-a", now=datetime.now(UTC)
    )
    service.advance_once(operation, token=token)

    reloaded = control.project_deletion.get_deletion(operation.id)
    assert reloaded is not None
    assert reloaded.stage == "global_records"
    assert project_dir.exists(), "the files a naive retry would have abandoned"

    # The crashed process never released its claim; a new boot recovers it.
    assert control.project_deletion.clear_stale_claims(current_boot_id="boot-b") == 1

    resumed = ProjectDeletionService(
        backend=backend, control_plane=control, boot_id="boot-b"
    ).run_to_completion(str(pid))

    assert resumed.id == operation.id, "resumed the same operation, not a new one"
    assert resumed.stage == "done"
    assert backend.verify_project_absent(pid) == []
    assert not project_dir.exists()


@pytest.mark.integration
def test_two_runners_cannot_advance_one_operation(
    service: ProjectDeletionService, backend: DuckdbBackend, control: SqliteControlPlane
) -> None:
    pid = _seed_project(backend)
    operation = service.request_deletion(str(pid))
    now = datetime.now(UTC)

    assert control.project_deletion.claim_next(token="a", boot_id="boot-a", now=now)
    assert (
        control.project_deletion.claim_next(token="b", boot_id="boot-a", now=now)
        is None
    )

    # And a runner whose claim was swept out from under it cannot still write.
    control.project_deletion.clear_stale_claims(current_boot_id="boot-b")
    assert not control.project_deletion.advance(
        operation.id, "global_records", token="a", at=now
    )


@pytest.mark.integration
def test_a_busy_project_parks_without_spending_its_retry_budget(
    service: ProjectDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    deployment: DeploymentConfig,
) -> None:
    """An apply worker owns the project database. Waiting for it is not a
    failure, and must not walk a healthy operation into the terminal cap."""

    pid = _seed_project(backend, open_backend=False)
    operation = service.request_deletion(str(pid))

    held = ProjectDbLease(_resolve_project_path(deployment, pid), role="worker")
    held.acquire()
    try:
        token = "runner"
        assert control.project_deletion.claim(
            operation.id, token=token, boot_id="boot-a", now=datetime.now(UTC)
        )
        for _ in range(MAX_ATTEMPTS + 2):
            service.advance_once(
                control.project_deletion.get_deletion(operation.id), token=token
            )
        parked = control.project_deletion.get_deletion(operation.id)
        assert parked is not None
        assert parked.error_category == "blocked"
        assert parked.attempts == 0, "parking must not consume the retry budget"
        assert parked.stage == "pending"
        assert f"PID {os.getpid()}" in (parked.error_message or "")
        control.project_deletion.release(operation.id, token=token)
    finally:
        held.release()

    # Once the worker lets go, the same operation completes.
    assert service.run_to_completion(str(pid)).stage == "done"


@pytest.mark.integration
def test_a_terminal_error_stops_retrying(
    service: ProjectDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A permanent EACCES must not retry every two seconds forever."""

    pid = _seed_project(backend)
    operation = service.request_deletion(str(pid))

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(backend, "delete_project_records_if_present", _refuse)

    token = "runner"
    assert control.project_deletion.claim(
        operation.id, token=token, boot_id="boot-a", now=datetime.now(UTC)
    )
    for _ in range(MAX_ATTEMPTS):
        current = control.project_deletion.get_deletion(operation.id)
        assert current is not None
        service.advance_once(current, token=token)

    failed = control.project_deletion.get_deletion(operation.id)
    assert failed is not None
    assert failed.stage == "failed"
    assert failed.error_category == "terminal"
    assert failed.next_attempt_at is None
    # And the reconciler will not pick it up again.
    assert (
        control.project_deletion.claim_next(
            token="next", boot_id="boot-a", now=datetime.now(UTC) + timedelta(hours=1)
        )
        is None
    )


@pytest.mark.integration
def test_deletion_parks_while_the_plane_has_a_running_workflow(
    service: ProjectDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    tmp_path: Path,
) -> None:
    """A workflow the plane still runs for the project parks the deletion
    before anything is removed — whether or not it holds the file claim yet."""

    from tests._support.workflow_plane import open_running_phase

    pid = _seed_project(backend)
    phase = open_running_phase(control, pid, "data_preparation")

    operation = service.run_to_completion(str(pid))

    assert operation.error_category == "blocked"
    assert operation.stage == "pending"
    assert phase.workflow_run_id in (operation.error_message or "")
    assert (tmp_path / "projects" / str(pid)).exists()
