"""Tier 4 — durable account deletion (§7.2).

The riskiest operation in the system: it destroys projects, files and an
identity across three stores, and it cannot be undone. What is asserted here is
mostly what must NOT happen — a session issued around the freeze, an identity
deleted while a project it owns survives, a last administrator locked out, a
deletion that forgets what it was doing after a crash.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ghsci.api.account_deletion import AccountDeletionService
from ghsci.api.deletion_service import ProjectDeletionService
from ghsci.settings import DeploymentConfig
from ghsci.storage.duckdb import DuckdbBackend
from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import (
    AuthSession,
    LastActiveAdminError,
    UnknownUserError,
    UserDeletingError,
    UserDeletionOperation,
)
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config

_NOW = datetime.now(UTC)


@pytest.fixture
def deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
                "uploads_dir": str(tmp_path / "uploads"),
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
def auth(tmp_path: Path) -> AuthStore:
    return AuthStore(tmp_path / "auth.sqlite")


@pytest.fixture
def service(
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
    deployment: DeploymentConfig,
) -> AccountDeletionService:
    return AccountDeletionService(
        backend=backend,
        control_plane=control,
        auth_store=auth,
        deployment=deployment,
        projects=ProjectDeletionService(
            backend=backend, control_plane=control, boot_id="boot-a"
        ),
    )


def _user(auth: AuthStore, email: str, role: str = "member") -> AuthUserId:
    uid = AuthUserId(uuid.uuid4())
    with auth.repository() as repo:
        repo.create_user(
            user_id=uid,
            email=email,
            email_normalized=email,
            email_verified=True,
            display_name=None,
            password_hash=None,
            role=role,
            created_at=_NOW,
        )
    return uid


def _project(backend: DuckdbBackend, control: SqliteControlPlane, owner_id: str) -> str:
    project_id = uuid.uuid4()
    config = make_project_config()
    control.project_config.save_draft(
        project_id,
        name="Owned",
        codename=f"owned-{project_id.hex[:8]}",
        config=config.model_dump(mode="json", by_alias=True),
        create_if_absent=True,
        owner_id=owner_id,
    )
    backend.open_project_backend(project_id)
    return str(project_id)


@pytest.mark.integration
def test_deleting_an_account_removes_its_projects_and_then_the_identity(
    service: AccountDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
    tmp_path: Path,
) -> None:
    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    project_id = _project(backend, control, str(ada))
    assert (tmp_path / "projects" / project_id).exists()

    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)
    _drive(service, auth, operation.id)

    final = _reload(auth, operation.id)
    assert final.stage == "done"
    assert final.target_email_hint is None
    assert control.project_config.list_projects() == []
    assert not (tmp_path / "projects" / project_id).exists()
    with auth.repository() as repo, pytest.raises(UnknownUserError):
        repo.get_user(ada)


@pytest.mark.integration
def test_deletion_anonymises_the_invitations_addressed_to_the_account(
    service: AccountDeletionService, auth: AuthStore
) -> None:
    """The row survives, the address does not.

    An accepted invite records who vouched for whom, which is worth keeping;
    the address it was sent to is not. A LIVE invite would be a different
    matter — it is a credential keyed by that address, and rewriting the key
    would let the accept path mint a user called `deleted:{uuid}` — but the
    freeze already revoked every one of those, which is what this pins.
    """

    ada = _user(auth, "ada@example.org")
    admin = _user(auth, "admin@example.org", role="admin")
    with auth.repository() as repo:
        spent = AuthInviteId(uuid.uuid4())
        repo.create_invite(
            invite_id=spent,
            email_normalized="ada@example.org",
            token_hash="t" * 64,
            role="member",
            purpose="invite",
            invited_by=admin,
            created_at=_NOW,
            expires_at=_NOW.replace(year=_NOW.year + 1),
        )
        repo.redeem_invite(spent, accepted_user_id=ada, at=_NOW)
        # ...and a live `account_recovery` invite, which the freeze must revoke
        # rather than leave for the anonymisation to skip.
        live = AuthInviteId(uuid.uuid4())
        repo.create_invite(
            invite_id=live,
            email_normalized="ada@example.org",
            token_hash="u" * 64,
            role="member",
            purpose="account_recovery",
            invited_by=admin,
            created_at=_NOW,
            expires_at=_NOW.replace(year=_NOW.year + 1),
        )

    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)
    _drive(service, auth, operation.id)

    with auth.repository() as repo:
        rows = {invite.id: invite for invite in repo.list_invites()}
    assert rows[spent].email_normalized.startswith("deleted:")
    assert rows[spent].invited_by == admin, "who vouched survives"
    assert rows[spent].accepted_user_id is None, "who was let in does not"
    # Revoked at freeze time, so it too is anonymised — and there was never a
    # window in which a live credential for this address outlived the account.
    assert rows[live].revoked_at is not None
    assert rows[live].email_normalized.startswith("deleted:")


@pytest.mark.integration
def test_the_freeze_disables_and_revokes_before_anything_is_destroyed(
    service: AccountDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
) -> None:
    """`frozen` is already destructive — that is why it is the first recorded
    state rather than `pending`. A second delete names the same operation."""

    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    project_id = _project(backend, control, str(ada))

    first = service.freeze(ada, email_hint="ada@example.org", actor_id=None)
    second = service.freeze(ada, email_hint="ada@example.org", actor_id=None)
    assert first.id == second.id

    with auth.repository() as repo:
        assert repo.get_user(ada).status == "disabled"
        assert repo.is_user_deleting(ada) is True
    # ...and the project is still there: the freeze captures, it does not
    # destroy.
    assert [str(p.id) for p in control.project_config.list_projects()] == [project_id]

    # The auth.sqlite race the maintenance lease does not cover. The lease
    # drains admitted PROJECT mutations; a login already in flight is an
    # auth.sqlite operation. The check lives inside the issuing transaction, so
    # whichever side wins SQLite's write serialization wins.
    with auth.repository() as repo, pytest.raises(UserDeletingError):
        repo.issue_session(
            AuthSession(
                id_hash="h" * 64,
                user_id=ada,
                state="active",
                generation=1,
                created_at=_NOW,
                last_used_at=_NOW,
                expires_at=_NOW,
                absolute_expires_at=_NOW,
            )
        )


@pytest.mark.integration
def test_the_last_active_administrator_is_refused_with_nothing_destroyed(
    service: AccountDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
) -> None:
    """`set_status`'s guard fires NOW, at freeze. Finalization would be far too
    late to be a safe refusal."""

    boss = _user(auth, "boss@example.org", role="admin")
    project_id = _project(backend, control, str(boss))

    with pytest.raises(LastActiveAdminError):
        service.freeze(boss, email_hint="boss@example.org", actor_id=None)

    with auth.repository() as repo:
        assert repo.get_user(boss).status == "active", "not even disabled"
        assert repo.is_user_deleting(boss) is False
    assert [str(p.id) for p in control.project_config.list_projects()] == [project_id]


@pytest.mark.integration
def test_finalization_refuses_while_a_captured_project_is_unaccounted_for(
    service: AccountDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
) -> None:
    """Otherwise the identity goes while a project it owns still exists — and
    that project is then owned by nobody, visible to nobody, deletable by
    nobody."""

    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    _project(backend, control, str(ada))
    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)

    token = _claim(auth, operation.id)
    with auth.repository() as repo:
        assert repo.finalize_user_deletion(operation.id, token=token, at=_NOW) is False
        assert repo.get_user(ada).status == "disabled", "still there"


@pytest.mark.integration
def test_a_failed_deletion_remains_the_only_account_tombstone(
    service: AccountDeletionService, auth: AuthStore
) -> None:
    """`failed` stops automatic retries; it does not revive the account."""

    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)

    with auth.repository() as repo:
        repo.record_user_deletion_failure(
            operation.id,
            category="terminal",
            message="operator intervention required",
            next_attempt_at=None,
            at=_NOW,
        )
        failed = repo.get_user_deletion(operation.id)
        assert failed is not None
        assert failed.stage == "failed"
        assert failed.resume_stage == "frozen"
        assert repo.is_user_deleting(ada) is True

        with pytest.raises(UserDeletingError):
            repo.set_status(ada, "active")
        with pytest.raises(UserDeletingError):
            repo.set_password(ada, "new-hash", changed_at=_NOW)
        with pytest.raises(UserDeletingError):
            repo.create_invite(
                invite_id=AuthInviteId(uuid.uuid4()),
                email_normalized="ada@example.org",
                token_hash="t" * 64,
                role="member",
                purpose="account_recovery",
                invited_by=None,
                created_at=_NOW,
                expires_at=_NOW.replace(year=_NOW.year + 1),
            )

    second = service.freeze(ada, email_hint="ada@example.org", actor_id=None)
    assert second.id == operation.id


@pytest.mark.integration
def test_reopening_a_failed_deletion_resumes_its_last_completed_stage(
    service: AccountDeletionService, auth: AuthStore
) -> None:
    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)
    token = _claim(auth, operation.id)

    with auth.repository() as repo:
        assert repo.advance_user_deletion(
            operation.id, "projects_deleted", token=token, at=_NOW
        )
        repo.release_user_deletion(operation.id, token=token)
        repo.record_user_deletion_failure(
            operation.id,
            category="terminal",
            message="uploads permission denied",
            next_attempt_at=None,
            at=_NOW,
        )
        failed = repo.get_user_deletion(operation.id)
        assert failed is not None and failed.resume_stage == "projects_deleted"
        assert repo.reopen_user_deletion(operation.id, at=_NOW)
        reopened = repo.get_user_deletion(operation.id)

    assert reopened is not None
    assert reopened.stage == "projects_deleted"
    assert reopened.resume_stage is None


@pytest.mark.integration
def test_a_pass_deletes_exactly_one_project(
    service: AccountDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
) -> None:
    """The reconciler runs at concurrency 1, so an account with three projects
    must not hold the only runner through three full deletions. Each is its own
    pass, recorded on its captured row, and the stage does not move until the
    set drains — which is also what lets every other queued deletion interleave.

    The set is written down at freeze time because the projects are destroyed
    before the identity row an enumeration would key off: after a crash, only
    the captured set still knows what the operation was working on.
    """

    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    owned = sorted(_project(backend, control, str(ada)) for _ in range(3))

    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)

    deleted_after_each_pass = []
    for _ in range(3):
        token = _claim(auth, operation.id)
        try:
            service.advance_once(_reload(auth, operation.id), token=token)
        finally:
            with auth.repository() as repo:
                repo.release_user_deletion(operation.id, token=token)
        with auth.repository() as repo:
            captured = repo.captured_projects(operation.id)
        deleted_after_each_pass.append(
            sum(1 for entry in captured if entry.state == "deleted")
        )
        # Still `frozen`: the stage advances only once nothing is left.
        assert _reload(auth, operation.id).stage == "frozen"

    assert deleted_after_each_pass == [1, 2, 3]
    # Re-enumerating now finds nothing; the captured set still names all three.
    assert service.owned_project_ids(str(ada)) == []
    assert sorted(entry.project_id for entry in captured) == owned
    assert all(entry.project_deletion_operation_id is not None for entry in captured)
    assert (
        sorted(str(record.id) for record in control.project_config.list_projects())
        == []
    )

    # And the pass after the last one is what moves the stage on.
    _drive(service, auth, operation.id)
    assert _reload(auth, operation.id).stage == "done"


@pytest.mark.integration
def test_a_project_whose_deletion_is_parked_still_blocks_the_account(
    service: AccountDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
) -> None:
    """A project whose own deletion is parked behind a running workflow is
    hidden from the project lists (spec D4) but still exists and is still
    being written. The freeze has to capture it, so the account is not
    finalised under it."""

    from tests._support.workflow_plane import open_running_phase

    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    project_id = _project(backend, control, str(ada))
    open_running_phase(control, project_id, "data_preparation")
    parked = service._projects.request_and_start(project_id)  # noqa: SLF001
    assert parked.error_category == "blocked"

    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)
    for _ in range(8):  # as _drive, but a blocked operation backs off
        token = str(uuid.uuid4())
        with auth.repository() as repo:
            claimed = repo.claim_user_deletion(token=token, boot_id="boot-a", now=_NOW)
        if claimed is None:
            break
        try:
            service.advance_once(claimed, token=token)
        finally:
            with auth.repository() as repo:
                repo.release_user_deletion(operation.id, token=token)

    assert _reload(auth, operation.id).stage != "done"
    with auth.repository() as repo:
        assert repo.get_user(ada).status == "disabled", "still there"


def _drive(service: AccountDeletionService, auth: AuthStore, operation_id: str) -> None:
    """Claim, advance one stage, RELEASE — the loop the reconciler runs.

    Releasing each pass is the point: a claim held across passes is exactly the
    stale claim a crashed process leaves, and the next claimant must be able to
    take it.
    """

    for _ in range(8):
        current = _reload(auth, operation_id)
        if current.is_terminal:
            return
        token = _claim(auth, operation_id)
        try:
            service.advance_once(current, token=token)
        finally:
            with auth.repository() as repo:
                repo.release_user_deletion(operation_id, token=token)


def _claim(auth: AuthStore, operation_id: str) -> str:
    token = str(uuid.uuid4())
    with auth.repository() as repo:
        claimed = repo.claim_user_deletion(token=token, boot_id="boot-a", now=_NOW)
        assert claimed is not None and claimed.id == operation_id
    return token


def _reload(auth: AuthStore, operation_id: str) -> UserDeletionOperation:
    with auth.repository() as repo:
        operation = repo.get_user_deletion(operation_id)
    assert operation is not None
    return operation


def _drive_past_backoff(service: AccountDeletionService, auth: AuthStore) -> None:
    """The reconciler's loop, with the clock past every wait between tries."""
    later = datetime.now(UTC) + timedelta(days=1)
    for _ in range(40):
        token = str(uuid.uuid4())
        with auth.repository() as repo:
            claimed = repo.claim_user_deletion(token=token, boot_id="b", now=later)
        if claimed is None:
            return
        try:
            service.advance_once(claimed, token=token)
        finally:
            with auth.repository() as repo:
                repo.release_user_deletion(claimed.id, token=token)


@pytest.mark.integration
def test_an_account_whose_project_would_not_go_can_be_resumed(
    service: AccountDeletionService,
    backend: DuckdbBackend,
    control: SqliteControlPlane,
    auth: AuthStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The account never outlives nor predeceases its project: while the project
    cannot go the identity stays, and once it can, an administrator's resume
    finishes both."""
    ada = _user(auth, "ada@example.org")
    _user(auth, "admin@example.org", role="admin")
    project_id = uuid.UUID(_project(backend, control, str(ada)))
    operation = service.freeze(ada, email_hint="ada@example.org", actor_id=None)

    def full(_pid: str) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as broken:
        broken.setattr(control, "delete_project_records", full)
        _drive_past_backoff(service, auth)
    assert _reload(auth, operation.id).stage == "failed"
    assert control.project_config.exists_unfiltered(project_id)
    with auth.repository() as repo:
        repo.get_user(ada)  # raises if the identity went
        repo.reopen_user_deletion(operation.id, at=datetime.now(UTC))

    _drive_past_backoff(service, auth)

    assert _reload(auth, operation.id).stage == "done"
    assert not control.project_config.exists_unfiltered(project_id)
