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
from tests._support.backends import CONTRACT_BACKENDS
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


@pytest.fixture
def service(
    backend: DuckdbBackend, control: SqliteControlPlane
) -> ProjectDeletionService:
    return ProjectDeletionService(
        backend=backend, control_plane=control, boot_id="boot-a"
    )


def _seed_project(
    backend: DuckdbBackend, control: SqliteControlPlane, *, open_backend: bool = True
):
    """``open_backend=False`` leaves the project's lease free, so a test can
    hold it itself — ``flock`` conflicts per open file description, so this
    process opening the project is indistinguishable from a worker doing it."""

    pid = uuid4()
    cfg = make_project_config()
    seed_project(control.project_config, pid, cfg)
    control.project_config.create_snapshot(pid, cfg, source="api", code_version="t")
    if open_backend:
        backend.open_project_backend(pid)  # materialises the on-disk project dir
    return pid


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

    pid = _seed_project(backend, control)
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
    assert resumed.completed_at is not None
    assert backend.verify_project_absent(pid) == []
    assert not project_dir.exists()


@pytest.mark.integration
def test_two_runners_cannot_advance_one_operation(
    service: ProjectDeletionService, backend: DuckdbBackend, control: SqliteControlPlane
) -> None:
    pid = _seed_project(backend, control)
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

    pid = _seed_project(backend, control, open_backend=False)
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

    pid = _seed_project(backend, control)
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

    pid = _seed_project(backend, control)
    phase = open_running_phase(control, pid, "data_preparation")

    operation = service.run_to_completion(str(pid))

    assert operation.error_category == "blocked"
    assert operation.stage == "pending"
    assert phase.workflow_run_id in (operation.error_message or "")
    assert (tmp_path / "projects" / str(pid)).exists()


@pytest.mark.integration
def test_a_project_being_deleted_is_invisible(tmp_path: Path) -> None:
    """Spec D4: a parked deletion hides the project from every list and
    lookup, yet its codename stays taken; a terminal failure shows it again."""

    from fastapi.testclient import TestClient

    from tests._support.duckdb_backend import duckdb_backend
    from tests._support.workflow_plane import app_over, open_running_phase

    with duckdb_backend(tmp_path / "backend") as backend:
        app = app_over(backend, tmp_path)
        plane = app.state.control_plane
        client = TestClient(app)
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "X", "codename": "x"},
        )
        open_running_phase(plane, pid, "data_preparation")
        operation = app.state.deletion_service.request_and_start(pid)
        assert operation.error_category == "blocked"

        def listed() -> set[str]:
            return {p["project_id"] for p in client.get("/api/v1/projects").json()}

        assert pid not in listed()
        assert client.get(f"/api/v1/projects/{pid}/draft").status_code == 404
        other = str(uuid4())
        created = client.put(
            f"/api/v1/projects/{other}/draft?create_if_absent=true",
            json={"name": "X", "codename": "x"},
        )
        assert created.json()["codename"] == "x_2"

        plane.project_deletion.record_failure(
            operation.id,
            category="terminal",
            message="gave up",
            next_attempt_at=None,
            at=datetime.now(UTC),
        )
        assert pid in listed()


@pytest.mark.integration
@pytest.mark.parametrize("backend_kind", CONTRACT_BACKENDS)
def test_a_workflow_cannot_start_on_a_project_being_deleted(
    backend_kind: str, tmp_path: Path
) -> None:
    """Spec D4: workflow start and deletion are serialised in the plane. Once
    the deletion removed the global records, a start is a 404 and the Postgres
    anchor is not re-created."""

    from fastapi.testclient import TestClient

    from tests._support.backends import open_backend, postgres_anchor
    from tests._support.workflow_plane import app_over

    with open_backend(backend_kind, tmp_path / "backend") as backend:
        app = app_over(backend, tmp_path)
        client = TestClient(app)
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json={"name": "X", "codename": "x"},
        )
        operation = app.state.deletion_service.request_and_start(pid)
        assert operation.stage == "global_records"

        response = client.post(
            f"/api/v1/projects/{pid}/workflow-runs",
            json={"target_phase": "data_preparation"},
        )

        assert response.status_code == 404, response.text
        assert app.state.control_plane.workflow.list_non_terminal_workflows() == []
        if backend_kind == "postgres":
            assert postgres_anchor(backend, pid) is None


@pytest.mark.integration
def test_the_deletion_service_runs_on_the_maintenance_backend(
    tmp_path: Path,
) -> None:
    """On Postgres the app backend is the restricted ``ghsci_app`` pool. The
    reconciler acts with no principal, so under the tenant policy its
    ``verified`` check would see no ``projects`` row and report a surviving
    anchor as gone. Deletion has to run on the maintenance backend."""

    from ghsci.api import create_app
    from tests._support.duckdb_backend import duckdb_backend
    from tests._support.workflow_plane import make_control_plane

    with (
        duckdb_backend(tmp_path / "app") as app_backend,
        duckdb_backend(tmp_path / "maintenance") as maintenance_backend,
    ):
        app = create_app(
            app_backend,
            control_plane=make_control_plane(tmp_path),
            maintenance_backend=maintenance_backend,
        )

        service = app.state.deletion_service
        assert service._backend is maintenance_backend  # noqa: SLF001


@pytest.mark.integration
def test_a_deletion_opened_while_a_workflow_starts_refuses_the_start(
    tmp_path: Path,
) -> None:
    """The race the in-transaction lookup exists for: the draft was read
    before the deletion was recorded, and the deletion is recorded before the
    workflow is planned. The start must still be refused."""

    from fastapi.testclient import TestClient

    from tests._support.duckdb_backend import duckdb_backend
    from tests._support.workflow_plane import app_over

    with duckdb_backend(tmp_path / "backend") as backend:
        app = app_over(backend, tmp_path)
        plane = app.state.control_plane
        client = TestClient(app)
        pid = str(uuid4())
        client.put(
            f"/api/v1/projects/{pid}/draft?create_if_absent=true",
            json=make_project_config().model_dump(mode="json"),
        )
        create_snapshot = plane.project_config.create_snapshot

        def snapshot_then_delete(*args: object, **kwargs: object) -> object:
            snapshot = create_snapshot(*args, **kwargs)
            app.state.deletion_service.request_deletion(pid)
            return snapshot

        plane.project_config.create_snapshot = snapshot_then_delete

        response = client.post(
            f"/api/v1/projects/{pid}/workflow-runs",
            json={"target_phase": "data_preparation"},
        )

        assert response.status_code == 404, response.text
        assert plane.workflow.list_non_terminal_workflows() == []


@pytest.mark.integration
def test_the_owner_can_delete_again_after_a_failed_deletion(
    service: ProjectDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deletion that gave up is taken up again by the next request, instead of
    answering with the old failure for ever."""

    def reconcile() -> None:
        later = datetime.now(UTC) + timedelta(days=1)
        for _ in range(40):
            token = str(uuid4())
            op = control.project_deletion.claim_next(
                token=token, boot_id="b", now=later
            )
            if op is None:
                return
            try:
                service.advance_once(op, token=token)
            finally:
                control.project_deletion.release(op.id, token=token)

    def denied(_pid: object) -> None:
        raise PermissionError(13, "Permission denied")

    project_id = _seed_project(backend, control)
    with monkeypatch.context() as broken:
        broken.setattr(backend, "remove_project_storage_if_present", denied)
        first = service.request_and_start(project_id, requested_by=None)
        reconcile()
    assert service.get_operation(first.id).stage == "failed"

    again = service.request_and_start(project_id, requested_by=None)
    reconcile()

    assert service.get_operation(again.id).stage == "done"
    assert not control.project_config.exists_unfiltered(ProjectId(project_id))
