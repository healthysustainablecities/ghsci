"""Tier 2 — personal access tokens (21_MULTI_USER.md §4.10) over a temp store.

What a token is on the wire, what the store keeps of it, and the resolution
rule: one indexed read by the public id, then a constant-time comparison of
an HMAC keyed by the server secret. The HTTP surface is
``tests/e2e/test_personal_access_tokens.py``.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

from ghsci.auth import tokens
from ghsci.auth.errors import InvalidAccessTokenError
from ghsci.auth.tokens import (
    TOKEN_PREFIX,
    AccessTokenService,
    new_access_token,
    parse_access_token,
)
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import AuthUser, IdentityRepository
from ghsci.storage.sqlite.auth_store import AuthStore

pytestmark = pytest.mark.unit

_T0 = datetime(2026, 8, 8, 12, 0, 0, tzinfo=UTC)
_SHAPE = re.compile(r"^ghsci_pat_[A-Za-z0-9]{12}_[A-Za-z0-9]{43}$")


def _settings(secret: str = "s" * 48, **overrides: object) -> AuthSettings:
    return AuthSettings(mode="enforced", secret_key=secret, **overrides)  # type: ignore[arg-type]


@pytest.fixture
def store(tmp_path: Path) -> Iterator[AuthStore]:
    store = AuthStore(tmp_path / "auth.sqlite")
    yield store
    store.close()


def _user(repo: IdentityRepository, email: str = "u@x.it") -> AuthUser:
    return repo.create_user(
        user_id=AuthUserId(uuid.uuid4()),
        email=email,
        email_normalized=email,
        email_verified=True,
        display_name=None,
        password_hash="h",
        role="member",
        created_at=_T0,
    )


def _issue(
    service: AccessTokenService,
    repo: IdentityRepository,
    user: AuthUser,
    *,
    days: int = 90,
) -> str:
    _, raw = service.issue(
        repo,
        user,
        name="notebook",
        scopes=["projects:read"],
        now=_T0,
        expires_at=_T0 + timedelta(days=days),
    )
    return raw


def test_a_token_is_prefixed_for_secret_scanners_and_carries_256_random_bits() -> None:
    raw, public_id = new_access_token()
    assert _SHAPE.match(raw), raw
    assert raw.startswith(TOKEN_PREFIX) and TOKEN_PREFIX == "ghsci_pat_"
    assert parse_access_token(raw) == public_id
    secret = raw.rsplit("_", 1)[1]
    # Every character is drawn uniformly from 62, so the entropy is exact.
    assert len(secret) * math.log2(62) >= 256
    # Base62 only: no `-` or `_` inside a part, so a double click selects the
    # whole token and the separators are unambiguous.
    assert new_access_token()[0] != raw


@pytest.mark.parametrize(
    "candidate",
    [
        "",
        "ghsci_pat_",
        "ghp_" + "a" * 56,
        "ghsci_pat_" + "a" * 12 + "_" + "b" * 42,
        "ghsci_pat_" + "a" * 11 + "_" + "b" * 43,
        "ghsci_pat_" + "a" * 12 + "-" + "b" * 43,
        "ghsci_pat_" + "a" * 12 + "_" + "b" * 42 + "!",
        " ghsci_pat_" + "a" * 12 + "_" + "b" * 43,
        "ghsci_pat_" + "a" * 12 + "_" + "b" * 43 + "\n",
    ],
)
def test_anything_but_the_exact_shape_is_not_a_token(candidate: str) -> None:
    assert parse_access_token(candidate) is None


def test_the_store_keeps_an_hmac_under_the_server_secret_never_the_token(
    store: AuthStore, tmp_path: Path
) -> None:
    service = AccessTokenService(_settings())
    with store.repository() as repo:
        user = _user(repo)
        raw = _issue(service, repo, user)
    digest = service.digest(raw)
    assert digest != hashlib.sha256(raw.encode()).hexdigest()
    # Keyed: another server secret gives another value for the same token.
    assert AccessTokenService(_settings("t" * 48)).digest(raw) != digest
    secret = raw.rsplit("_", 1)[1]
    for path in tmp_path.glob("auth.sqlite*"):
        content = path.read_bytes()
        assert raw.encode() not in content, path
        assert secret.encode() not in content, path


def test_resolution_is_one_lookup_and_a_constant_time_comparison(
    store: AuthStore,
) -> None:
    service = AccessTokenService(_settings())
    with store.repository() as repo:
        user = _user(repo)
        raw = _issue(service, repo, user)
        with mock.patch.object(
            tokens.hmac, "compare_digest", wraps=hmac.compare_digest
        ) as compare:
            token, resolved = service.resolve(repo, raw, now=_T0)
        assert compare.call_count == 1
    assert resolved.id == user.id
    assert token.scopes == ("projects:read",)
    assert token.public_id == parse_access_token(raw)


def test_a_wrong_secret_with_a_real_public_id_is_refused(store: AuthStore) -> None:
    service = AccessTokenService(_settings())
    with store.repository() as repo:
        user = _user(repo)
        raw = _issue(service, repo, user)
        forged = raw[:-43] + ("A" if raw[-43] != "A" else "B") + raw[-42:]
        with pytest.raises(InvalidAccessTokenError) as caught:
            service.resolve(repo, forged, now=_T0)
    # Named for the audit trail, never for the caller: every refusal is one 401.
    assert caught.value.reason == "mismatch"
    assert caught.value.user_id == str(user.id)


def test_a_token_minted_under_another_secret_does_not_verify(store: AuthStore) -> None:
    with store.repository() as repo:
        user = _user(repo)
        raw = _issue(AccessTokenService(_settings("t" * 48)), repo, user)
        with pytest.raises(InvalidAccessTokenError) as caught:
            AccessTokenService(_settings()).resolve(repo, raw, now=_T0)
    assert caught.value.reason == "mismatch"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("expire", "expired"),
        ("revoke", "revoked"),
        ("disable", "inactive"),
        ("restore", "superseded"),
    ],
)
def test_every_ended_token_is_refused(
    store: AuthStore, change: str, reason: str
) -> None:
    service = AccessTokenService(_settings())
    with store.repository() as repo:
        user = _user(repo)
        raw = _issue(service, repo, user, days=1)
        token, _ = service.resolve(repo, raw, now=_T0)
        now = _T0
        if change == "expire":
            now = _T0 + timedelta(days=1)
        elif change == "revoke":
            assert repo.revoke_access_token(user.id, token.id, at=_T0)
        elif change == "disable":
            repo.set_status(user.id, "disabled")
        else:
            # The supported restore bumps the generation (§12): a token from
            # before it dies, so a restored backup cannot resurrect a revoked one.
            repo.bump_generation(at=_T0)
        with pytest.raises(InvalidAccessTokenError) as caught:
            service.resolve(repo, raw, now=now)
    assert caught.value.reason == reason


def test_unknown_and_malformed_tokens_are_refused(store: AuthStore) -> None:
    service = AccessTokenService(_settings())
    with store.repository() as repo:
        with pytest.raises(InvalidAccessTokenError) as unknown:
            service.resolve(repo, new_access_token()[0], now=_T0)
        with pytest.raises(InvalidAccessTokenError) as malformed:
            service.resolve(repo, "not-a-token", now=_T0)
    assert unknown.value.reason == "unknown"
    assert malformed.value.reason == "malformed"


def test_last_use_is_written_at_most_once_per_interval(store: AuthStore) -> None:
    service = AccessTokenService(_settings())
    with store.repository() as repo:
        user = _user(repo)
        raw = _issue(service, repo, user)
        token, _ = service.resolve(repo, raw, now=_T0)
        assert service.touch_if_stale(repo, token, now=_T0)
        token, _ = service.resolve(repo, raw, now=_T0 + timedelta(minutes=1))
        assert token.last_used_at == _T0
        # A busy script inside the interval writes nothing.
        assert not service.touch_if_stale(repo, token, now=_T0 + timedelta(minutes=14))
        later = _T0 + tokens.LAST_USED_WRITE_INTERVAL
        assert service.touch_if_stale(repo, token, now=later)
        token, _ = service.resolve(repo, raw, now=later)
    assert token.last_used_at == later


def test_expiry_is_required_with_a_default_and_a_ceiling() -> None:
    settings = _settings()
    assert settings.access_token_default_ttl_days == 90
    assert settings.access_token_max_ttl_days == 365
    service = AccessTokenService(settings)
    assert service.expires_at(None, now=_T0) == _T0 + timedelta(days=90)
    assert service.expires_at(365, now=_T0) == _T0 + timedelta(days=365)
    for out_of_range in (0, -1, 366):
        with pytest.raises(ValueError):
            service.expires_at(out_of_range, now=_T0)
    with pytest.raises(ValueError):
        AuthSettings(access_token_max_ttl_days=366)
    with pytest.raises(ValueError):
        AuthSettings(access_token_default_ttl_days=30, access_token_max_ttl_days=7)


def test_the_scopes_are_a_closed_vocabulary() -> None:
    assert tokens.TOKEN_SCOPES == ("projects:read", "workflows:run")
