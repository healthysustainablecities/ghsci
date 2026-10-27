"""Tier 2 — §4.2/§4.9 session policy over a real (temp) identity store."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ghsci.auth.sessions import SessionService
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import AuthUser, IdentityRepository
from ghsci.storage.sqlite.auth_store import AuthStore

pytestmark = pytest.mark.unit

_T0 = datetime(2026, 8, 8, 12, 0, 0, tzinfo=UTC)


def _settings(**overrides: object) -> AuthSettings:
    base: dict[str, object] = {
        "mode": "enforced",
        "secret_key": "s" * 48,
        "session_idle_ttl_s": 7 * 24 * 3600,
        "session_absolute_ttl_s": 30 * 24 * 3600,
        "admin_session_idle_ttl_s": 12 * 3600,
        "admin_session_absolute_ttl_s": 7 * 24 * 3600,
    }
    base.update(overrides)
    return AuthSettings(**base)  # type: ignore[arg-type]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[AuthStore]:
    store = AuthStore(tmp_path / "auth.sqlite")
    yield store
    store.close()


def _make_user(repo: IdentityRepository, *, role: str = "member") -> AuthUser:
    return repo.create_user(
        user_id=AuthUserId(uuid.uuid4()),
        email="u@x.it" if role == "member" else "a@x.it",
        email_normalized="u@x.it" if role == "member" else "a@x.it",
        email_verified=True,
        display_name=None,
        password_hash="h",
        role=role,  # type: ignore[arg-type]
        created_at=_T0,
    )


def test_issue_resolve_round_trip_and_raw_value_never_stored(
    store: AuthStore, tmp_path: Path
) -> None:
    service = SessionService(_settings())
    with store.repository() as repo:
        user = _make_user(repo)
        raw = service.issue(
            repo, user, state="active", now=_T0, client_ip="1.2.3.4", user_agent="UA"
        )
        resolved = service.resolve(repo, raw, now=_T0 + timedelta(hours=1))
        assert resolved is not None
        session, resolved_user = resolved
        assert resolved_user.id == user.id
        assert session.ip_hash is not None and session.ip_hash != "1.2.3.4"
    store.close()
    # §11: the raw cookie value must not appear anywhere in the DB file.
    db_bytes = (tmp_path / "auth.sqlite").read_bytes()
    assert raw.encode() not in db_bytes


def test_resolution_rejections_are_uniform(store: AuthStore) -> None:
    service = SessionService(_settings())
    with store.repository() as repo:
        user = _make_user(repo)

        raw = service.issue(
            repo, user, state="active", now=_T0, client_ip=None, user_agent=None
        )
        service.revoke(repo, raw, now=_T0)
        assert service.resolve(repo, raw, now=_T0) is None  # revoked

        raw2 = service.issue(
            repo, user, state="active", now=_T0, client_ip=None, user_agent=None
        )
        assert (
            service.resolve(repo, raw2, now=_T0 + timedelta(days=8)) is None
        )  # idle-expired

        raw3 = service.issue(
            repo, user, state="active", now=_T0, client_ip=None, user_agent=None
        )
        repo.bump_generation(at=_T0)
        assert service.resolve(repo, raw3, now=_T0) is None  # stale generation

        raw4 = service.issue(
            repo, user, state="active", now=_T0, client_ip=None, user_agent=None
        )
        other_admin = repo.create_user(
            user_id=AuthUserId(uuid.uuid4()),
            email="keep@x.it",
            email_normalized="keep@x.it",
            email_verified=True,
            display_name=None,
            password_hash="h",
            role="admin",
            created_at=_T0,
        )
        assert other_admin.role == "admin"
        repo.set_status(user.id, "disabled")
        assert service.resolve(repo, raw4, now=_T0) is None  # disabled user

        assert service.resolve(repo, "no-such-token", now=_T0) is None  # unknown


def test_admin_ttls_are_shorter(store: AuthStore) -> None:
    service = SessionService(_settings())
    with store.repository() as repo:
        admin = _make_user(repo, role="admin")
        raw = service.issue(
            repo, admin, state="active", now=_T0, client_ip=None, user_agent=None
        )
        # Idle 12h: alive at 11h, dead at 13h.
        assert service.resolve(repo, raw, now=_T0 + timedelta(hours=11)) is not None
        assert service.resolve(repo, raw, now=_T0 + timedelta(hours=13)) is None


def test_touch_is_coarse(store: AuthStore) -> None:
    service = SessionService(_settings())
    with store.repository() as repo:
        user = _make_user(repo)
        raw = service.issue(
            repo, user, state="active", now=_T0, client_ip=None, user_agent=None
        )
        resolved = service.resolve(repo, raw, now=_T0 + timedelta(minutes=5))
        assert resolved is not None
        session, resolved_user = resolved

        # <15 min: no write.
        service.touch_if_stale(
            repo, session, resolved_user, now=_T0 + timedelta(minutes=5)
        )
        again = service.resolve(repo, raw, now=_T0 + timedelta(minutes=6))
        assert again is not None and again[0].last_used_at == session.last_used_at

        # ≥15 min: refreshed.
        service.touch_if_stale(
            repo, session, resolved_user, now=_T0 + timedelta(minutes=20)
        )
        refreshed = service.resolve(repo, raw, now=_T0 + timedelta(minutes=21))
        assert refreshed is not None
        assert refreshed[0].last_used_at == _T0 + timedelta(minutes=20)


def test_rotation_destroys_the_old_session(store: AuthStore) -> None:
    """§4.8 fixation: login/accept/password-change/MFA-promotion must swap ids."""

    service = SessionService(_settings())
    with store.repository() as repo:
        user = _make_user(repo)
        raw_old = service.issue(
            repo, user, state="pending_mfa", now=_T0, client_ip=None, user_agent=None
        )
        old = service.resolve(repo, raw_old, now=_T0)
        assert old is not None
        raw_new = service.rotate(
            repo,
            old[0],
            user,
            state="active",
            now=_T0,
            client_ip=None,
            user_agent=None,
            mfa_verified_at=_T0,
        )
        assert raw_new != raw_old
        assert service.resolve(repo, raw_old, now=_T0) is None
        promoted = service.resolve(repo, raw_new, now=_T0)
        assert promoted is not None and promoted[0].state == "active"


def test_fingerprints_differ_under_two_secrets(store: AuthStore) -> None:
    a = SessionService(_settings(secret_key="a" * 48))
    b = SessionService(_settings(secret_key="b" * 48))
    assert a.fingerprint("203.0.113.7") != b.fingerprint("203.0.113.7")


def test_recent_mfa_window(store: AuthStore) -> None:
    service = SessionService(_settings(recent_mfa_window_s=900))
    with store.repository() as repo:
        user = _make_user(repo, role="admin")
        raw = service.issue(
            repo,
            user,
            state="active",
            now=_T0,
            client_ip=None,
            user_agent=None,
            mfa_verified_at=_T0,
        )
        resolved = service.resolve(repo, raw, now=_T0)
        assert resolved is not None
        assert service.has_recent_mfa(resolved[0], now=_T0 + timedelta(minutes=10))
        assert not service.has_recent_mfa(resolved[0], now=_T0 + timedelta(minutes=20))
        assert service.has_recent_mfa(
            resolved[0], now=_T0 + timedelta(minutes=9), max_age_s=600
        )
        assert not service.has_recent_mfa(
            resolved[0], now=_T0 + timedelta(minutes=11), max_age_s=600
        )


def test_recent_sign_in_window(store: AuthStore) -> None:
    """The re-authentication an account with neither a password nor an
    authenticator can give: a sign-in this recent. Sessions rotate at every
    sign-in, so ``created_at`` is when it happened."""

    service = SessionService(_settings(recent_mfa_window_s=900))
    with store.repository() as repo:
        user = _make_user(repo)
        raw = service.issue(
            repo, user, state="active", now=_T0, client_ip=None, user_agent=None
        )
        resolved = service.resolve(repo, raw, now=_T0)
        assert resolved is not None
        session = resolved[0]
        assert service.has_recent_sign_in(session, now=_T0 + timedelta(minutes=14))
        assert not service.has_recent_sign_in(session, now=_T0 + timedelta(minutes=16))
