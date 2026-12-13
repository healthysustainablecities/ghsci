"""Tier 4 — ownership transfer moves the files too (§6.5).

The failure this exists to prevent is quiet: change ``owner_id`` alone and the
project opens fine for its new owner, then every operation that touches a
boundary file fails with a path error — because the file still sits under the
*old* owner's upload root, outside the new owner's sandbox.

So the claims are: the referenced uploads land in the destination root, the
draft is rewritten to point at them, the new owner owns it, and a
transfer interrupted part-way resumes rather than restarting or duplicating.
Plus the two refusals — a running workflow, and a destination that cannot hold
projects.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghsci.api.transfer_service import OwnershipTransferService, TransferRefused
from ghsci.settings import DeploymentConfig
from ghsci.storage.interfaces.isolation import TransferOperation
from ghsci.storage.interfaces.workflow import WorkflowRunRow
from ghsci.storage.manager import StorageManager
from ghsci.uploads import user_uploads_root
from tests._support.backends import CONTRACT_BACKENDS

pytestmark = pytest.mark.integration

NOW = datetime(2026, 8, 9, 11, 0, tzinfo=UTC)
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    data = tmp_path / "data"
    data.mkdir()
    (data / "uploads").mkdir()
    return DeploymentConfig(storage={"data_dir": data, "uploads_dir": data / "uploads"})


@pytest.fixture
def manager(deployment: DeploymentConfig):  # type: ignore[no-untyped-def]
    instance = StorageManager(deployment=deployment)
    backend = instance.open_global_backend()
    try:
        yield instance
    finally:
        instance.close_control_plane()
        close = getattr(backend, "close", None)
        if callable(close):
            close()


def _service(deployment: DeploymentConfig, manager: StorageManager):  # type: ignore[no-untyped-def]
    control = manager.open_control_plane()
    return OwnershipTransferService(
        projects=control.project_config,
        anchor=manager.open_maintenance_backend().project_anchor,
        isolation=control.isolation,
        workflows=control.workflow,
        uploads_dir=deployment.storage.uploads_dir,
        now=lambda: NOW,
    )


def _project_with_upload(
    deployment: DeploymentConfig, manager: StorageManager, owner: str
) -> tuple[str, Path]:
    root = Path(user_uploads_root(deployment.storage.uploads_dir, owner))
    root.mkdir(parents=True, exist_ok=True)
    boundary = root / "boundary.gpkg"
    boundary.write_bytes(b"\x00gpkg-payload")

    project_id = uuid.uuid4()
    manager.open_control_plane().project_config.save_draft(
        project_id,
        name="Turin",
        codename="turin",
        config={"region": {"path": str(boundary)}},
        create_if_absent=True,
        owner_id=owner,
    )
    return str(project_id), boundary


def _owner(manager: StorageManager, project_id: str) -> str | None:
    for record in manager.open_control_plane().project_config.list_projects():
        if str(record.id) == project_id:
            return record.owner_id  # type: ignore[no-any-return]
    raise AssertionError(project_id)


def test_the_upload_moves_into_the_destination_root(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    project_id, boundary = _project_with_upload(deployment, manager, ALICE)

    _service(deployment, manager).transfer(
        project_id, dst_owner_id=BOB, idempotency_key="k1"
    )

    bob_root = Path(user_uploads_root(deployment.storage.uploads_dir, BOB))
    assert (
        bob_root / "projects" / project_id / "boundary.gpkg"
    ).read_bytes() == boundary.read_bytes()
    # Copied, never moved: a crash after a delete would destroy data nothing
    # else holds, and the source is reclaimed by a separate sweep.
    assert boundary.exists()


def test_the_draft_points_at_the_new_path(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """Without this the project is transferred and instantly broken: its config
    names a file outside the new owner's sandbox."""

    project_id, _ = _project_with_upload(deployment, manager, ALICE)

    _service(deployment, manager).transfer(
        project_id, dst_owner_id=BOB, idempotency_key="k1"
    )

    draft = manager.open_control_plane().project_config.get_draft(uuid.UUID(project_id))
    assert draft is not None
    path = draft["region"]["path"]
    assert str(user_uploads_root(deployment.storage.uploads_dir, BOB)) in path
    assert Path(path).exists()


def test_the_new_owner_owns_the_project_afterwards(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    project_id, _ = _project_with_upload(deployment, manager, ALICE)

    operation = _service(deployment, manager).transfer(
        project_id, dst_owner_id=BOB, idempotency_key="k1"
    )

    assert operation.state == "done"
    assert _owner(manager, project_id) == BOB


def test_a_retry_resumes_the_same_operation(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """The idempotency key is what makes a client timeout safe: retrying must
    not start a second operation over the same files."""

    project_id, _ = _project_with_upload(deployment, manager, ALICE)
    service = _service(deployment, manager)

    first = service.transfer(project_id, dst_owner_id=BOB, idempotency_key="k1")
    second = service.transfer(project_id, dst_owner_id=BOB, idempotency_key="k1")

    assert first.id == second.id
    assert second.state == "done"


def test_an_interrupted_transfer_resumes_rather_than_restarting(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """The crash/resume claim, driven through the real ledger.

    A killed process leaves the operation non-terminal at whatever step it
    reached. Retrying with the SAME key must carry it forward from there —
    not start a second operation, and not re-copy an asset it already has.
    """

    project_id, _ = _project_with_upload(deployment, manager, ALICE)
    control = manager.open_control_plane()
    service = _service(deployment, manager)

    # Step one only, then "crash": the copy is durable, nothing else ran.
    operation = control.isolation.start_transfer(
        TransferOperation(
            id=str(uuid.uuid4()),
            project_id=project_id,
            src_owner_id=ALICE,
            dst_owner_id=BOB,
            state="pending",
            idempotency_key="k1",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    service._copy_assets(
        operation,
        service._plan_moves(  # noqa: SLF001
            manager.open_control_plane().project_config.get_draft(
                uuid.UUID(project_id)
            ),
            ALICE,
            Path(user_uploads_root(deployment.storage.uploads_dir, BOB)),
            project_id=project_id,
        ),
    )
    control.isolation.advance_transfer(operation.id, "uploads_copied", at=NOW)
    copied_at = control.isolation.assets_for_transfer(operation.id)[0].copied_at

    resumed = service.transfer(project_id, dst_owner_id=BOB, idempotency_key="k1")

    assert resumed.id == operation.id, "a resume must not start a second operation"
    assert resumed.state == "done"
    assert _owner(manager, project_id) == BOB
    assets = control.isolation.assets_for_transfer(operation.id)
    assert len(assets) == 1 and assets[0].copied_at == copied_at


def _only_operation(control) -> str:  # type: ignore[no-untyped-def]
    row = control._con.execute(  # noqa: SLF001 - test inspecting the ledger
        "SELECT id FROM ownership_transfer_operation ORDER BY created_at LIMIT 1"
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_a_running_workflow_refuses_the_transfer(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """An apply worker has the uploads path baked into a live subprocess;
    moving files under it produces a half-ingested project."""

    project_id, _ = _project_with_upload(deployment, manager, ALICE)
    manager.open_control_plane().workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid.uuid4()),
            project_id=project_id,
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase="data_preparation",
            recompute_policy="if_changed",
            stop_after_phase=True,
            status="running",
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by=ALICE,
            code_version="v1",
            trace_context=None,
            created_at=NOW,
        )
    )

    with pytest.raises(TransferRefused) as caught:
        _service(deployment, manager).transfer(
            project_id, dst_owner_id=BOB, idempotency_key="k1"
        )

    assert caught.value.code == "workflow_active"
    assert _owner(manager, project_id) == ALICE


def test_a_destination_codename_collision_writes_nothing(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """The refusal precedes the ledger, file copy and config rewrite.

    Owner-scoped codenames make this ordinary: Alice and Bob may both have a
    `turin`. Transferring Alice's row must not turn its draft into Bob paths
    before the authoritative unique index refuses the owner update.
    """

    project_id, alice_boundary = _project_with_upload(deployment, manager, ALICE)
    _bob_project, bob_boundary = _project_with_upload(deployment, manager, BOB)
    bob_boundary.write_bytes(b"bob-original")
    before = manager.open_control_plane().project_config.get_draft(
        uuid.UUID(project_id)
    )

    with pytest.raises(TransferRefused) as caught:
        _service(deployment, manager).transfer(
            project_id, dst_owner_id=BOB, idempotency_key="collision-k1"
        )

    assert caught.value.code == "destination_codename_conflict"
    assert _owner(manager, project_id) == ALICE
    assert (
        manager.open_control_plane().project_config.get_draft(uuid.UUID(project_id))
        == before
    )
    assert alice_boundary.exists()
    assert bob_boundary.read_bytes() == b"bob-original"
    count = (
        manager.open_control_plane()
        ._con.execute(  # noqa: SLF001
            "SELECT COUNT(*) FROM ownership_transfer_operation"
        )
        .fetchone()
    )
    assert count is not None and int(count[0]) == 0


def test_a_collision_after_preflight_cannot_overwrite_or_rewrite(
    deployment: DeploymentConfig,
    manager: StorageManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The unique index is the race arbiter, after copies have been staged.

    This simulates a destination project appearing immediately after the early
    check. Its identically named upload remains untouched, and the atomic
    authority publish rolls the source draft and owner back together.
    """

    project_id, _alice_boundary = _project_with_upload(deployment, manager, ALICE)
    _bob_project, bob_boundary = _project_with_upload(deployment, manager, BOB)
    bob_boundary.write_bytes(b"bob-must-survive")
    service = _service(deployment, manager)
    monkeypatch.setattr(
        service, "_assert_destination_available", lambda record, owner: None
    )
    before = manager.open_control_plane().project_config.get_draft(
        uuid.UUID(project_id)
    )

    with pytest.raises(TransferRefused) as caught:
        service.transfer(
            project_id, dst_owner_id=BOB, idempotency_key="late-collision-k1"
        )

    assert caught.value.code == "destination_codename_conflict"
    assert _owner(manager, project_id) == ALICE
    assert (
        manager.open_control_plane().project_config.get_draft(uuid.UUID(project_id))
        == before
    )
    assert bob_boundary.read_bytes() == b"bob-must-survive"
    staged = (
        Path(user_uploads_root(deployment.storage.uploads_dir, BOB))
        / "projects"
        / project_id
        / "boundary.gpkg"
    )
    assert staged.read_bytes() == b"\x00gpkg-payload"


def test_a_concurrent_transfer_with_a_different_key_is_refused(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    project_id, _ = _project_with_upload(deployment, manager, ALICE)
    control = manager.open_control_plane()
    service = _service(deployment, manager)
    service.transfer(project_id, dst_owner_id=BOB, idempotency_key="k1")
    # Force the ledger back to a non-terminal state, as a crashed run would.
    control.isolation.advance_transfer(_only_operation(control), "mirrored", at=NOW)

    with pytest.raises(TransferRefused) as caught:
        service.transfer(project_id, dst_owner_id=ALICE, idempotency_key="other")

    assert caught.value.code == "transfer_in_progress"


def test_an_unknown_project_is_refused(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    with pytest.raises(TransferRefused) as caught:
        _service(deployment, manager).transfer(
            str(uuid.uuid4()), dst_owner_id=BOB, idempotency_key="k1"
        )

    assert caught.value.code == "project_not_found"


def test_an_owner_with_an_inflight_transfer_is_found_in_either_direction(
    deployment: DeploymentConfig, manager: StorageManager
) -> None:
    """Account deletion asks "is a transfer involving this owner in flight?",
    and both directions matter: a transfer INTO a user hands them a project
    moments before the account that owns it disappears.

    One query on the transfer ledger, not a scan of every project asking
    whether it has one — the cost belongs to the transfers there are, which is
    nearly always none, rather than to the size of the installation.
    """

    project_id, _ = _project_with_upload(deployment, manager, ALICE)
    control = manager.open_control_plane()
    isolation = control.isolation
    assert isolation.active_transfer_for_owner(ALICE) is None

    _service(deployment, manager).transfer(
        project_id, dst_owner_id=BOB, idempotency_key="k1"
    )
    # Completed transfers are terminal and must not keep refusing deletions.
    assert isolation.active_transfer_for_owner(ALICE) is None
    assert isolation.active_transfer_for_owner(BOB) is None

    operation = _only_operation(control)
    isolation.advance_transfer(operation, "mirrored", at=NOW)

    assert isolation.active_transfer_for_owner(ALICE) is not None
    assert isolation.active_transfer_for_owner(BOB) is not None
    assert isolation.active_transfer_for_owner(str(uuid.uuid4())) is None


@pytest.mark.parametrize("backend_kind", CONTRACT_BACKENDS)
def test_a_transfer_stored_mid_way_by_the_old_code_resumes(
    backend_kind: str, tmp_path: Path, deployment: DeploymentConfig
) -> None:
    """Spec D8: the old code stored ``duck_updated`` once the global store had
    the new owner and draft; the import copied those into the plane. Resuming
    ensures the anchor and finishes: plane and anchor both name the
    destination."""

    from ghsci.storage.ids import ProjectId
    from ghsci.storage.interfaces.project_config import ProjectRecord
    from ghsci.storage.sqlite.backend import SqliteControlPlane
    from tests._support.backends import open_backend, postgres_anchor

    with open_backend(backend_kind, tmp_path / "backend") as backend:
        plane = SqliteControlPlane(tmp_path / "control.sqlite")
        try:
            pid = ProjectId(uuid.uuid4())
            record = plane.project_config.save_draft(
                pid,
                name="Turin",
                codename="turin",
                config={},
                create_if_absent=True,
                owner_id=BOB,
            )
            backend.project_anchor.ensure(
                ProjectRecord(**{**record.model_dump(), "owner_id": ALICE})
            )
            operation = plane.isolation.start_transfer(
                TransferOperation(
                    id=str(uuid.uuid4()),
                    project_id=str(pid),
                    src_owner_id=ALICE,
                    dst_owner_id=BOB,
                    state="duck_updated",
                    idempotency_key="k1",
                    created_at=NOW,
                    updated_at=NOW,
                )
            )

            resumed = OwnershipTransferService(
                projects=plane.project_config,
                anchor=backend.project_anchor,
                isolation=plane.isolation,
                workflows=plane.workflow,
                uploads_dir=deployment.storage.uploads_dir,
                now=lambda: NOW,
            ).transfer(str(pid), dst_owner_id=BOB, idempotency_key="k1")

            assert resumed.id == operation.id
            assert resumed.state == "done"
            assert plane.project_config.get_project(pid).owner_id == BOB
            if backend_kind == "postgres":
                assert postgres_anchor(backend, pid) == (BOB, True)
        finally:
            plane.close()
