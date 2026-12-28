"""Tier 5 — the §11 auth flow: bootstrap → invite → accept → TOTP → me →
logout, then recovery-by-re-invite revoking every other session.

Runs over the real HTTP surface (TestClient; cookies ride the jar), against
an ``enforced``-mode app built the same hermetic way as the documentation
factory — sentinel, store and data dir all under ``tmp_path``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from ghsci.auth.ratelimit import RequestRateLimiter
from tests._support.auth_http import (
    DEFAULT_PASSWORD,
    accept_invite,
    enroll_and_verify_totp,
    login,
    logout,
)
from tests._support.identity import seed_invite

pytestmark = pytest.mark.e2e


@pytest.fixture
def app_root(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def client(app_root: Path) -> Iterator[TestClient]:
    yield TestClient(build_documentation_app(app_root))


def _bootstrap_invite_token(
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """Run the real CLI against the same store the app uses; parse the
    fragment URL it prints."""

    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(app_root))
    assert bootstrap_main(["--email", "Boss@X.it"]) == 0
    printed = capsys.readouterr().out
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", printed)
    assert match, printed
    # Idempotent only once an admin EXISTS; a second run before acceptance
    # mints a fresh invite for the same address (revoke-and-replace is unit-
    # tested; here we only need one token).
    return match.group(1)


def test_bootstrap_invite_accept_totp_me_logout(
    client: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = _bootstrap_invite_token(app_root, capsys, monkeypatch)

    probe = client.post("/api/v1/auth/invites/probe", json={"token": token})
    assert probe.status_code == 200, probe.text
    assert probe.json() == {
        "email": "boss@x.it",
        "role": "admin",
        "expires_at": probe.json()["expires_at"],
        "existing_account": False,
    }
    assert probe.headers["cache-control"] == "no-store"

    accepted = accept_invite(client, token)
    assert accepted["mfa_required"] is True  # §4.9: admins always challenge

    # The login page's onMount reads /me to decide whether to skip the password
    # step; a pending_mfa session must resolve there (session_any) and still
    # report mfa_required, or a first-time admin is stranded retyping the
    # password they just set.
    pending = client.get("/api/v1/auth/me")
    assert pending.status_code == 200 and pending.json()["mfa_required"] is True

    secret, recovery_codes = enroll_and_verify_totp(client)
    assert len(recovery_codes) == 10

    # Re-enrolling once confirmed is refused; the login page relies on this 409
    # to tell "show the setup key" from "just ask for a code".
    assert client.post("/api/v1/auth/totp/enroll").status_code == 409

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["mfa_required"] is False

    logout(client)
    assert client.get("/api/v1/auth/me").status_code == 401

    # Second run of the CLI is a no-op once the admin exists.
    assert bootstrap_main(["--email", "boss@x.it"]) == 0
    assert "already exists" in capsys.readouterr().out

    # Full login round-trip incl. the TOTP step.
    login(client, "boss@x.it", totp_secret=secret)
    assert client.get("/api/v1/auth/me").status_code == 200


def test_a_half_finished_two_step_sign_in_can_be_left(
    client: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # "Back to sign in" on the code step ends the pending session; while it lasts, the
    # login page goes straight back to the code.
    accept_invite(client, _bootstrap_invite_token(app_root, capsys, monkeypatch))
    pending = dict(client.cookies)
    logout(client)
    client.cookies.update(pending)
    assert client.get("/api/v1/auth/me").status_code == 401


def test_reinvite_resets_password_and_revokes_other_sessions(
    client: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = _bootstrap_invite_token(app_root, capsys, monkeypatch)
    accept_invite(client, token)
    secret, recovery_codes = enroll_and_verify_totp(client)

    # A second browser holds its own session. (Recovery-code challenge — the
    # whole test runs inside one TOTP window and codes are single-use.)
    other = TestClient(client.app)
    login(other, "boss@x.it", recovery_code=recovery_codes[0])
    assert other.get("/api/v1/auth/me").status_code == 200

    # Recovery: a fresh invite for the SAME address; accepting it resets the
    # password instead of creating a user (§4.5) — and kills other sessions.
    runtime = client.app.state.auth_runtime  # type: ignore[attr-defined]
    seed_invite(
        runtime.store,
        email="boss@x.it",
        raw_token="recovery-token-raw",
        role="member",  # ignored for an existing account (§4.5)
        purpose="account_recovery",
    )
    probe = client.post(
        "/api/v1/auth/invites/probe", json={"token": "recovery-token-raw"}
    )
    assert probe.status_code == 200 and probe.json()["existing_account"] is True

    new_password = "a-brand-new-passphrase-99"
    accepted = accept_invite(client, "recovery-token-raw", password=new_password)
    # Existing account keeps its ADMIN role — the invite's 'member' is ignored.
    assert accepted["role"] == "admin"

    # The other browser's session died with the reset.
    assert other.get("/api/v1/auth/me").status_code == 401

    # Old password dead, new one lives (through the TOTP step).
    bad = client.post(
        "/api/v1/auth/login",
        json={"email": "boss@x.it", "password": DEFAULT_PASSWORD},
    )
    assert bad.status_code == 401
    login(client, "boss@x.it", new_password, totp_secret=secret)


def test_invalid_and_expired_probes_share_one_shape(
    client: TestClient,
    app_root: Path,
) -> None:
    runtime = client.app.state.auth_runtime  # type: ignore[attr-defined]
    from datetime import timedelta

    seed_invite(
        runtime.store,
        email="old@x.it",
        raw_token="expired-token",
        ttl=timedelta(seconds=-1),
    )
    unknown = client.post("/api/v1/auth/invites/probe", json={"token": "nope"})
    expired = client.post("/api/v1/auth/invites/probe", json={"token": "expired-token"})
    assert unknown.status_code == expired.status_code == 404
    # §4.5: no oracle — identical problem bodies modulo per-request ids.
    volatile = {"request_id", "trace_id"}
    unknown_body = {k: v for k, v in unknown.json().items() if k not in volatile}
    expired_body = {k: v for k, v in expired.json().items() if k not in volatile}
    assert unknown_body == expired_body


def test_invalid_accept_is_rejected_before_argon2(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A random token must never buy an attacker one expensive password hash."""

    runtime = client.app.state.auth_runtime  # type: ignore[attr-defined]

    def unexpected_hash(_password: str) -> str:
        pytest.fail("invalid invite reached Argon2")

    monkeypatch.setattr(runtime.passwords, "hash", unexpected_hash)
    response = client.post(
        "/api/v1/auth/invites/accept",
        json={"token": "unknown-token", "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_token"


def test_public_auth_request_budget_returns_retry_after(client: TestClient) -> None:
    """Invite endpoints count requests, rather than nonexistent auth failures."""

    runtime = client.app.state.auth_runtime  # type: ignore[attr-defined]
    client.app.state.auth_runtime = replace(
        runtime,
        limiter_public_auth=RequestRateLimiter(max_requests=1, window_s=3600),
        limiter_public_auth_global=RequestRateLimiter(
            max_requests=100, window_s=3600, max_keys=1
        ),
    )

    first = client.post("/api/v1/auth/invites/probe", json={"token": "unknown"})
    refused = client.post("/api/v1/auth/invites/probe", json={"token": "unknown"})

    assert first.status_code == 404
    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) > 0
    assert refused.json()["code"] == "rate_limited"


def test_a_new_account_starts_with_no_projects(
    client: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§6.4 — the home page shows its first-project form, with the example
    beside it, only to an account with no projects."""
    token = _bootstrap_invite_token(app_root, capsys, monkeypatch)
    accept_invite(client, token)
    enroll_and_verify_totp(client)  # an admin session is pending_mfa until this

    listing = client.get("/api/v1/projects")
    assert listing.status_code == 200, listing.text
    assert listing.json() == []


def test_bootstrap_refuses_an_address_sign_in_would_refuse(
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`LoginRequest.email` is an ``EmailStr``. An administrator bootstrapped
    with an address it refuses could accept the invite and enrol TOTP, and then
    never sign in."""

    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(app_root))
    with pytest.raises(SystemExit) as stopped:
        bootstrap_main(["--email", "boss@intranet.test"])
    assert stopped.value.code == 2
    assert "special-use" in capsys.readouterr().err
