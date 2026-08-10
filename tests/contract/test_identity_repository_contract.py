"""Tier 3 — the ``IdentityRepository`` contract, written against the Protocol.

Only SQLite implements the port today, so this is deliberately **not**
parameterized over ``CONTROL_PLANE_BACKENDS`` — but every assertion goes
through the ``IdentityRepository`` Protocol type, so a future second adapter
inherits the suite by joining the fixture, changing nothing else.

The behaviours pinned here are the ones the spec calls contracts rather
than implementation detail: single-winner conditional transitions, the
last-admin guard, revoke-and-replace for expired invites, cascade shapes,
and DTO immutability.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from pydantic import ValidationError

from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import (
    AccessRequest,
    AuthSession,
    DuplicatePendingInviteError,
    DuplicateUserError,
    IdentityRepository,
    LastActiveAdminError,
    UnknownUserError,
    UserDeletionOperation,
    iter_dto_types,
)
from tests._support.identity import auth_store

pytestmark = pytest.mark.contract

_T0 = datetime(2026, 8, 8, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[IdentityRepository]:
    with auth_store(tmp_path) as store:
        with store.repository() as repository:
            yield repository


def _user(repo: IdentityRepository, email: str, *, role: str = "member") -> AuthUserId:
    return repo.create_user(
        user_id=AuthUserId(uuid.uuid4()),
        email=email,
        email_normalized=email,
        email_verified=True,
        display_name=None,
        password_hash="h",
        role=role,  # type: ignore[arg-type]
        created_at=_T0,
    ).id


def _invite(
    repo: IdentityRepository,
    email: str,
    token_hash: str,
    *,
    created_at: datetime = _T0,
    expires_at: datetime | None = None,
) -> AuthInviteId:
    invite_id = AuthInviteId(uuid.uuid4())
    repo.create_invite(
        invite_id=invite_id,
        email_normalized=email,
        token_hash=token_hash,
        role="member",
        purpose="invite",
        invited_by=None,
        created_at=created_at,
        expires_at=expires_at or (_T0 + timedelta(days=7)),
    )
    return invite_id


def _access_request(email: str) -> AccessRequest:
    return AccessRequest(
        id=str(uuid.uuid4()),
        email=email,
        email_normalized=email,
        created_at=_T0,
    )


def test_dtos_are_frozen_and_closed() -> None:
    for model in iter_dto_types():
        assert model.model_config.get("frozen") is True, model
        assert model.model_config.get("extra") == "forbid", model


def test_duplicate_email_is_a_typed_error(repo: IdentityRepository) -> None:
    _user(repo, "a@x.it")
    with pytest.raises(DuplicateUserError):
        _user(repo, "a@x.it")


def test_last_admin_guard_on_demote_disable_delete(
    repo: IdentityRepository,
) -> None:
    admin = _user(repo, "admin@x.it", role="admin")
    for attempt in (
        lambda: repo.set_role(admin, "member"),
        lambda: repo.set_status(admin, "disabled"),
        lambda: repo.delete_user(admin),
    ):
        with pytest.raises(LastActiveAdminError):
            attempt()
    # A second active admin releases the guard.
    repo.set_role(_user(repo, "second@x.it"), "admin")
    repo.set_role(admin, "member")


def test_expired_pending_invite_is_replaced_not_stuck(
    repo: IdentityRepository,
) -> None:
    _invite(
        repo,
        "b@x.it",
        "t-old",
        created_at=_T0 - timedelta(days=9),
        expires_at=_T0 - timedelta(days=2),
    )
    # Same address again while the old one is expired-but-pending: succeeds,
    # revoking the stale row in the same transaction (§4.5).
    _invite(repo, "b@x.it", "t-new", created_at=_T0)
    # A LIVE pending invite still blocks.
    with pytest.raises(DuplicatePendingInviteError):
        _invite(repo, "b@x.it", "t-third", created_at=_T0)


def test_redeem_invite_has_one_winner(repo: IdentityRepository) -> None:
    user = _user(repo, "c@x.it")
    invite = _invite(repo, "d@x.it", "t-1")
    assert repo.redeem_invite(invite, accepted_user_id=user, at=_T0) is True
    assert repo.redeem_invite(invite, accepted_user_id=user, at=_T0) is False


def test_consumables_have_one_winner(repo: IdentityRepository) -> None:
    from ghsci.storage.interfaces.identity import InviteFlow, OAuthTransaction

    invite = _invite(repo, "e@x.it", "t-2")
    repo.create_invite_flow(
        InviteFlow(
            id="flow-1",
            invite_id=invite,
            flow_hmac="hm",
            created_at=_T0,
            expires_at=_T0 + timedelta(minutes=10),
        )
    )
    assert repo.consume_invite_flow("flow-1", now=_T0) is not None
    assert repo.consume_invite_flow("flow-1", now=_T0) is None

    repo.create_oauth_transaction(
        OAuthTransaction(
            state_hash="sh-1",
            provider="google",
            browser_binding_hmac="bb",
            pkce_verifier="pk",
            created_at=_T0,
            expires_at=_T0 + timedelta(minutes=10),
        )
    )
    assert repo.consume_oauth_transaction("sh-1", now=_T0) is not None
    assert repo.consume_oauth_transaction("sh-1", now=_T0) is None
    # Expired ⇒ consuming fails even for a fresh row.
    repo.create_oauth_transaction(
        OAuthTransaction(
            state_hash="sh-2",
            provider="google",
            browser_binding_hmac="bb",
            pkce_verifier="pk",
            created_at=_T0,
            expires_at=_T0 - timedelta(seconds=1),
        )
    )
    assert repo.consume_oauth_transaction("sh-2", now=_T0) is None


def test_access_request_admission_deduplicates_and_caps_atomically(
    repo: IdentityRepository,
) -> None:
    assert (
        repo.admit_access_request(_access_request("a@example.org"), max_pending=2)
        == "stored"
    )
    assert (
        repo.admit_access_request(_access_request("a@example.org"), max_pending=2)
        == "duplicate"
    )
    assert (
        repo.admit_access_request(_access_request("b@example.org"), max_pending=2)
        == "stored"
    )
    assert (
        repo.admit_access_request(_access_request("c@example.org"), max_pending=2)
        == "full"
    )


def test_concurrent_access_requests_have_one_capacity_winner(tmp_path: Path) -> None:
    """Two connections racing for the final slot cannot both insert."""

    with auth_store(tmp_path) as store:
        barrier = Barrier(2)

        def admit(email: str) -> str:
            barrier.wait()
            with store.repository() as repository:
                return repository.admit_access_request(
                    _access_request(email), max_pending=1
                )

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(admit, ("race-a@example.org", "race-b@example.org"))
            )

    assert sorted(outcomes) == ["full", "stored"]


def test_delete_user_cascades_credentials(repo: IdentityRepository) -> None:
    admin = _user(repo, "root@x.it", role="admin")
    member = _user(repo, "m@x.it")
    assert admin  # keeps the guard satisfied while deleting the member
    repo.issue_session(
        AuthSession(
            id_hash="H" * 64,
            user_id=member,
            state="active",
            generation=1,
            created_at=_T0,
            last_used_at=_T0,
            expires_at=_T0 + timedelta(days=7),
            absolute_expires_at=_T0 + timedelta(days=30),
        )
    )
    repo.upsert_totp_credential(
        user_id=member, secret_ciphertext=b"ct", key_version="v1", created_at=_T0
    )
    repo.replace_recovery_codes(member, [("r1", "ch1")], created_at=_T0)
    repo.delete_user(member)
    assert repo.resolve_session("H" * 64) is None
    assert repo.get_totp_credential(member) is None
    with pytest.raises(UnknownUserError):
        repo.get_user(member)


def test_generation_is_monotonic(repo: IdentityRepository) -> None:
    assert repo.current_generation() == 1
    assert repo.bump_generation(at=_T0) == 2
    assert repo.bump_generation(at=_T0) == 3
    assert repo.current_generation() == 3


def test_frozen_dto_rejects_mutation(repo: IdentityRepository) -> None:
    user = repo.get_user(_user(repo, "f@x.it"))
    with pytest.raises(ValidationError):
        user.role = "admin"  # type: ignore[misc]


# --- console aggregates -----------------------------------------------


def test_confirmed_totp_user_ids_returns_only_confirmed(
    repo: IdentityRepository,
) -> None:
    """The set form exists so the administration console does not ask per row.

    ``get_totp_credential`` selects ``secret_ciphertext`` to answer a boolean
    about ``confirmed_at``; calling it once per account would pull every TOTP
    secret in the installation into process memory to render a table.
    """

    confirmed = _user(repo, "confirmed@example.org")
    pending = _user(repo, "pending@example.org")
    _user(repo, "none@example.org")

    for user_id in (confirmed, pending):
        repo.upsert_totp_credential(
            user_id=user_id,
            secret_ciphertext=b"x",
            key_version="v1",
            created_at=_T0,
        )
    repo.confirm_totp(confirmed, at=_T0)

    assert repo.confirmed_totp_user_ids() == {confirmed}


def test_deletion_stages_tells_stuck_from_in_progress(
    repo: IdentityRepository,
) -> None:
    """The stage, not a boolean.

    ``is_user_deleting`` tests ``stage <> 'done'`` because it is the
    fail-closed freeze predicate — it counts a FAILED deletion as one still
    running. A console that inherited that would hide the single account
    needing an administrator to resume the operation.
    """

    running = _user(repo, "running@example.org")
    stuck = _user(repo, "stuck@example.org")
    _user(repo, "untouched@example.org")

    operations = {}
    for user_id, email in (
        (running, "running@example.org"),
        (stuck, "stuck@example.org"),
    ):
        operations[user_id] = str(uuid.uuid4())
        repo.freeze_user_for_deletion(
            UserDeletionOperation(
                id=operations[user_id],
                target_user_id=user_id,
                target_email_hint=email,
                created_at=_T0,
                updated_at=_T0,
            ),
            [],
            at=_T0,
        )
    repo.record_user_deletion_failure(
        operations[stuck],
        category="terminal",
        message="manual repair required",
        next_attempt_at=None,
        at=_T0,
    )

    stages = repo.deletion_stages()

    assert stages[stuck] == "failed"
    assert stages[running] != "failed"
    assert repo.is_user_deleting(stuck), (
        "still frozen — the freeze predicate is coarser"
    )
