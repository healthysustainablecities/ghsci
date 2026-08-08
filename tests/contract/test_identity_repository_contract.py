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
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import (
    AuthSession,
    DuplicatePendingInviteError,
    DuplicateUserError,
    IdentityRepository,
    LastActiveAdminError,
    UnknownUserError,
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
