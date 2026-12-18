"""Tier 2 — pending sign-up storage over a temp auth store."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ghsci.storage.ids import AuthInviteId
from ghsci.storage.interfaces.identity import IdentityRepository, PendingSignup
from ghsci.storage.sqlite.auth_store import AuthStore

pytestmark = pytest.mark.unit

_T0 = datetime(2026, 12, 18, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[IdentityRepository]:
    store = AuthStore(tmp_path / "auth.sqlite")
    with store.repository() as repo:
        yield repo
    store.close()


def _signup(token: str, *, email: str = "ada@example.org", ttl_h: int = 24):
    return PendingSignup(
        id=str(uuid.uuid4()),
        email_normalized=email,
        invite_id=AuthInviteId(uuid.uuid4()),
        password_hash="argon",
        token_hash=token,
        created_at=_T0,
        expires_at=_T0 + timedelta(hours=ttl_h),
    )


def test_add_and_get_by_token_hash(repo: IdentityRepository) -> None:
    s = _signup("t1")
    repo.add_pending_signup(s)
    assert repo.get_pending_signup_by_token_hash("t1") == s
    assert repo.get_pending_signup_by_token_hash("nope") is None


def _later(s: PendingSignup, minutes: int) -> PendingSignup:
    return replace(s, created_at=_T0 + timedelta(minutes=minutes))


def test_add_keeps_three_live_and_drops_the_oldest(repo: IdentityRepository) -> None:
    rows = [_later(_signup(f"t{i}"), i) for i in range(4)]
    for row in rows[:3]:
        repo.add_pending_signup(row)
    assert all(repo.get_pending_signup_by_token_hash(r.token_hash) for r in rows[:3])

    repo.add_pending_signup(rows[3])

    assert repo.get_pending_signup_by_token_hash("t0") is None
    for row in rows[1:]:
        assert repo.get_pending_signup_by_token_hash(row.token_hash) == row


def test_add_cap_is_per_address(repo: IdentityRepository) -> None:
    for i in range(3):
        repo.add_pending_signup(_later(_signup(f"a{i}"), i))
    repo.add_pending_signup(_signup("b0", email="bob@example.org"))
    assert repo.get_pending_signup_by_token_hash("a0") is not None


def test_consume_cancels_siblings(repo: IdentityRepository) -> None:
    a, b = _signup("a"), _later(_signup("b"), 1)
    other = _signup("o", email="bob@example.org")
    for s in (a, b, other):
        repo.add_pending_signup(s)

    assert repo.consume_pending_signup(b.id, at=_T0) is True

    sibling = repo.get_pending_signup_by_token_hash("a")
    assert sibling is not None and sibling.consumed_at == _T0
    assert repo.consume_pending_signup(a.id, at=_T0) is False
    assert repo.get_pending_signup_by_token_hash("o") == other


def test_consume_once(repo: IdentityRepository) -> None:
    s = _signup("t1")
    repo.add_pending_signup(s)
    assert repo.consume_pending_signup(s.id, at=_T0) is True
    assert repo.consume_pending_signup(s.id, at=_T0) is False


def test_sweep_removes_expired_and_consumed(repo: IdentityRepository) -> None:
    expired = _signup("exp", email="a@x.org", ttl_h=1)
    done = _signup("done", email="b@x.org")
    live = _signup("live", email="c@x.org")
    for s in (expired, done, live):
        repo.add_pending_signup(s)
    repo.consume_pending_signup(done.id, at=_T0)
    repo.sweep_expired(_T0 + timedelta(hours=2))
    assert repo.get_pending_signup_by_token_hash("exp") is None
    assert repo.get_pending_signup_by_token_hash("done") is None
    assert repo.get_pending_signup_by_token_hash("live") == live
