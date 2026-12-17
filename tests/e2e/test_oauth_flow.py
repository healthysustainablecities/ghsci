"""Tier 5 — §4.6a OAuth against a stub provider answered in-process.

The provider's token/JWKS/user endpoints are an ``httpx.MockTransport`` on the
service's own client, so the whole flow — PKCE, nonce, browser binding,
single-use consumption, provider mix-up, GitHub's verified-email rule — makes
real requests without network access or real credentials.

The Google ID token is signed with a real RSA key generated here and served
through a real JWKS document, so signature verification is genuinely under
test rather than stubbed out.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from joserfc import jwt
from joserfc.jwk import RSAKey
from pydantic import SecretStr

from ghsci.api.app import create_app
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.auth.oauth import GOOGLE, OAuthService, ProviderMetadata
from ghsci.auth.passwords import hash_token
from ghsci.storage.ids import AuthInviteId
from ghsci.storage.interfaces.identity import InvitePurpose, UserRole
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.storage.sqlite.repositories.identity import SqliteIdentityRepository
from tests._support.duckdb_backend import duckdb_backend
from tests._support.identity import seed_user
from tests._support.workflow_plane import make_control_plane

pytestmark = pytest.mark.e2e

_KEY = RSAKey.generate_key(2048, parameters={"kid": "test-key"})
_ISSUER = "https://stub-provider.test"
_CLIENT_ID = "client-id"


class StubState:
    """What the stub should return next — mutated per test."""

    def __init__(self) -> None:
        self.email = "new@x.it"
        self.email_verified = True
        self.subject = "google-subject-1"
        self.nonce_override: str | None = None
        self.github_emails: list[dict[str, Any]] = [
            {"email": "gh@x.it", "primary": True, "verified": True}
        ]
        self.token_calls = 0


def _stub_provider(
    state: StubState, nonce_holder: dict[str, str]
) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        route = (request.method, request.url.path)
        if route == ("POST", "/token"):
            state.token_calls += 1
            claims = {
                "iss": _ISSUER,
                "aud": _CLIENT_ID,
                "sub": state.subject,
                "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
                "iat": int(datetime.now(UTC).timestamp()),
                "email": state.email,
                "email_verified": state.email_verified,
                "nonce": state.nonce_override or nonce_holder.get("nonce", ""),
            }
            id_token = jwt.encode({"alg": "RS256", "kid": "test-key"}, claims, _KEY)
            return httpx.Response(
                200, json={"access_token": "stub-access-token", "id_token": id_token}
            )
        if route == ("GET", "/jwks"):
            return httpx.Response(200, json={"keys": [_KEY.as_dict(private=False)]})
        if route == ("POST", "/gh/token"):
            state.token_calls += 1
            return httpx.Response(200, json={"access_token": "stub-gh-token"})
        if route == ("GET", "/gh/user"):
            return httpx.Response(
                200, json={"id": 4242, "login": "octo", "name": "Octo", "email": None}
            )
        if route == ("GET", "/gh/emails"):
            return httpx.Response(200, json=state.github_emails)
        return httpx.Response(404)

    return httpx.MockTransport(handle)


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[tuple[TestClient, StubState, AuthStore]]:
    state = StubState()
    nonce_holder: dict[str, str] = {}

    settings = documentation_auth_settings(tmp_path / ".sentinel").model_copy(
        update={
            "public_base_url": "http://testserver",
            "google_client_id": _CLIENT_ID,
            # SecretStr explicitly: model_copy(update=...) skips validation,
            # so a bare str would sit unwrapped in the SecretStr field.
            "google_client_secret": SecretStr("secret"),
            "github_client_id": _CLIENT_ID,
            "github_client_secret": SecretStr("secret"),
        }
    )
    metadata = {
        "google": ProviderMetadata(
            name="google",
            authorize_url="https://stub-provider.test/authorize",
            token_url="http://stub/token",
            scopes="openid email profile",
            issuer=_ISSUER,
            jwks_url="http://stub/jwks",
            extra_authorize_params=GOOGLE.extra_authorize_params,
        ),
        "github": ProviderMetadata(
            name="github",
            authorize_url="https://stub-provider.test/gh/authorize",
            token_url="http://stub/gh/token",
            scopes="read:user user:email",
            user_url="http://stub/gh/user",
            emails_url="http://stub/gh/emails",
        ),
    }
    service_client = httpx.Client(
        transport=_stub_provider(state, nonce_holder), base_url="http://stub"
    )
    store = AuthStore(tmp_path / "auth.sqlite")
    oauth = OAuthService(settings, http_client=service_client, metadata=metadata)

    with duckdb_backend(tmp_path / "db") as backend:
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            auth=settings,
            auth_store=store,
        )
        default_oauth = app.state.auth_runtime.oauth
        if default_oauth is not None:
            default_oauth.close()
        app.state.auth_runtime = type(app.state.auth_runtime)(
            **{**app.state.auth_runtime.__dict__, "oauth": oauth}
        )
        client = TestClient(app, raise_server_exceptions=False)
        # Capture the nonce the service generated so the stub can echo it.
        original_start = oauth.start

        def capturing_start(*args: Any, **kwargs: Any) -> Any:
            started = original_start(*args, **kwargs)
            query = parse_qs(urlparse(started.authorize_url).query)
            if "nonce" in query:
                nonce_holder["nonce"] = query["nonce"][0]
            return started

        oauth.start = capturing_start  # type: ignore[method-assign]
        yield client, state, store
    service_client.close()
    store.close()


def _start(
    client: TestClient, provider: str = "google", **params: str
) -> httpx.Response:
    return client.get(
        f"/api/v1/auth/oauth/{provider}/start",
        params=params,
        follow_redirects=False,
        headers={"sec-fetch-site": "same-origin"},
    )


def _callback(
    client: TestClient,
    start: httpx.Response,
    provider: str = "google",
    **overrides: str,
) -> httpx.Response:
    query = parse_qs(urlparse(start.headers["location"]).query)
    params = {"code": "stub-code", "state": query["state"][0], **overrides}
    return client.get(
        f"/api/v1/auth/oauth/{provider}/callback", params=params, follow_redirects=False
    )


def _seed_invite(
    store: AuthStore,
    email: str,
    token: str,
    *,
    role: UserRole = "member",
    purpose: InvitePurpose = "invite",
    expires_in: timedelta = timedelta(days=7),
) -> AuthInviteId:
    now = datetime.now(UTC)
    invite_id = AuthInviteId(uuid.uuid4())
    with store.repository() as repo:
        repo.create_invite(
            invite_id=invite_id,
            email_normalized=email,
            token_hash=hash_token(token),
            role=role,
            purpose=purpose,
            invited_by=None,
            created_at=now,
            expires_at=now + expires_in,
        )
    return invite_id


def _users_with_email(store: AuthStore, email: str) -> int:
    with store.repository() as repo:
        return sum(1 for u in repo.list_users() if u.email_normalized == email)


# --- capability + start ----------------------------------------------


def test_providers_lists_only_fully_configured(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, _, _ = harness
    listed = client.get("/api/v1/auth/providers")
    assert listed.status_code == 200
    assert listed.json()["providers"] == ["github", "google"]


def test_start_redirects_with_pkce_and_sets_the_binding_cookie(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, _, _ = harness
    started = _start(client)
    assert started.status_code == 302
    query = parse_qs(urlparse(started.headers["location"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] and query["state"] and query["nonce"]
    assert "ghsci_oauth_binding" in started.cookies


def test_cross_site_start_is_refused(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, _, _ = harness
    refused = client.get(
        "/api/v1/auth/oauth/google/start",
        follow_redirects=False,
        headers={"sec-fetch-site": "cross-site"},
    )
    assert refused.status_code == 302
    assert "error=cross_site_start" in refused.headers["location"]


# --- the happy paths --------------------------------------------------


def test_invite_bound_signup_creates_and_links(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, state, store = harness
    state.email = "new@x.it"
    _seed_invite(store, "new@x.it", "tok")
    assert (
        client.post("/api/v1/auth/invites/probe", json={"token": "tok"}).status_code
        == 200
    )

    done = _callback(client, _start(client))
    assert done.status_code == 302, done.text
    assert done.headers["location"] == "/"
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200 and me.json()["email"] == "new@x.it"


def test_second_sign_in_logs_in_by_subject_id(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, state, store = harness
    _seed_invite(store, "new@x.it", "tok")
    client.post("/api/v1/auth/invites/probe", json={"token": "tok"})
    _callback(client, _start(client))
    client.post("/api/v1/auth/logout")

    # Same subject id, DIFFERENT email: rule 1 logs the linked account in.
    state.email = "renamed@x.it"
    again = _callback(client, _start(client))
    assert again.status_code == 302
    assert client.get("/api/v1/auth/me").json()["email"] == "new@x.it"


def test_github_requires_a_verified_primary_email(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, state, store = harness
    # Private/unverified only → refuse, never fall back to a noreply address.
    state.github_emails = [{"email": "gh@x.it", "primary": True, "verified": False}]
    refused = _callback(client, _start(client, "github"), "github")
    assert refused.status_code == 302
    assert "error=no_verified_email" in refused.headers["location"]

    # A verified primary + a matching invite succeeds.
    state.github_emails = [{"email": "gh@x.it", "primary": True, "verified": True}]
    _seed_invite(store, "gh@x.it", "gh-tok")
    client.post("/api/v1/auth/invites/probe", json={"token": "gh-tok"})
    ok = _callback(client, _start(client, "github"), "github")
    assert ok.status_code == 302 and ok.headers["location"] == "/"


# --- the attacks ------------------------------------------------------


def test_a_consumed_transaction_cannot_be_replayed(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, state, store = harness
    _seed_invite(store, "new@x.it", "tok")
    client.post("/api/v1/auth/invites/probe", json={"token": "tok"})
    started = _start(client)
    first = _callback(client, started)
    assert first.status_code == 302 and first.headers["location"] == "/"

    replayed = _callback(client, started)
    assert "error=invalid_state" in replayed.headers["location"]


def test_replay_is_refused_even_when_the_exchange_failed(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    # Consume-before-exchange: a failed provider round trip still burns the
    # transaction, so the same state cannot be retried (§4.6a).
    client, state, _ = harness
    state.email_verified = False  # identity resolution will refuse
    started = _start(client)
    first = _callback(client, started)
    assert "error=no_verified_email" in first.headers["location"]

    state.email_verified = True
    replayed = _callback(client, started)
    assert "error=invalid_state" in replayed.headers["location"]


def test_provider_mix_up_is_refused(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    # A state minted for Google presented at GitHub's callback (RFC 9700).
    client, _, _ = harness
    started = _start(client, "google")
    crossed = _callback(client, started, "github")
    assert "error=provider_mismatch" in crossed.headers["location"]


def test_binding_mismatch_is_refused(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    # The transaction is bound to the browser that started it: a callback
    # replayed from a different session (no/foreign binding cookie) dies.
    client, _, _ = harness
    started = _start(client)
    client.cookies.delete("ghsci_oauth_binding")
    refused = _callback(client, started)
    assert "error=binding_mismatch" in refused.headers["location"]


def test_wrong_nonce_is_refused(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    # An ID token minted for a different transaction must not be accepted.
    client, state, _ = harness
    state.nonce_override = "not-the-nonce"
    refused = _callback(client, _start(client))
    assert "error=invalid_id_token" in refused.headers["location"]


def test_unknown_state_is_refused(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, _, _ = harness
    started = _start(client)
    forged = _callback(client, started, state="a-state-we-never-issued")
    assert "error=invalid_state" in forged.headers["location"]


def test_signup_without_an_invite_is_refused(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, state, _ = harness
    state.email = "stranger@x.it"
    refused = _callback(client, _start(client))
    assert "error=not_approved" in refused.headers["location"]


def test_failed_invite_redemption_rolls_back_user_link_and_session(
    harness: tuple[TestClient, StubState, AuthStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A conditional redemption loser must abort the whole identity commit.

    This models revocation/expiry at the transaction boundary. Returning a
    redirect from inside the transaction used to commit both the user and the
    provider link, allowing the next callback to log in without an invite.
    """

    client, state, store = harness
    state.email = "revoked-at-commit@x.it"
    _seed_invite(store, state.email, "tok")
    client.post("/api/v1/auth/invites/probe", json={"token": "tok"})
    started = _start(client)

    monkeypatch.setattr(
        SqliteIdentityRepository,
        "redeem_invite",
        lambda self, invite_id, *, accepted_user_id, at, flow_started_at=None: False,
    )
    refused = _callback(client, started)

    assert refused.status_code == 302
    assert "error=invite_required" in refused.headers["location"]
    with store.repository() as repo:
        assert repo.get_user_by_email(state.email) is None
        assert repo.get_oauth_account("google", state.subject) is None
    assert client.get("/api/v1/auth/me").status_code == 401


def test_account_disabled_while_linking_rolls_back_the_provider_link(
    harness: tuple[TestClient, StubState, AuthStore],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The status re-check and link are one all-or-nothing transaction."""

    client, state, store = harness
    state.email = "disabled-at-commit@x.it"
    user = seed_user(store, email=state.email)
    original = SqliteIdentityRepository.link_oauth_account

    def _link_then_disable(repo: SqliteIdentityRepository, account: Any) -> None:
        original(repo, account)
        repo.set_status(account.user_id, "disabled")

    monkeypatch.setattr(
        SqliteIdentityRepository, "link_oauth_account", _link_then_disable
    )
    refused = _callback(client, _start(client))

    assert refused.status_code == 302
    assert "error=account_disabled" in refused.headers["location"]
    with store.repository() as repo:
        assert repo.get_user(user.id).status == "active"
        assert repo.get_oauth_account("google", state.subject) is None
    assert client.get("/api/v1/auth/me").status_code == 401


# --- approved emails (sign in by verified address, no link) ------------


def test_google_start_requests_account_selection(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    # A colleague already signed into a personal Gmail must be asked which
    # account to use, or a wrong silent pick lands on not_approved.
    assert ("prompt", "select_account") in GOOGLE.extra_authorize_params
    client, _, _ = harness
    google = parse_qs(urlparse(_start(client).headers["location"]).query)
    assert google["prompt"] == ["select_account"]
    github = parse_qs(urlparse(_start(client, "github").headers["location"]).query)
    assert "prompt" not in github


def test_approved_email_signs_in_without_a_link(
    harness: tuple[TestClient, StubState, AuthStore],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, state, store = harness
    state.email = "new@x.it"
    invite_id = _seed_invite(store, "new@x.it", "tok")

    with caplog.at_level(logging.INFO, logger="ghsci.auth.audit"):
        done = _callback(client, _start(client))
    callbacks = [
        r.audit  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "audit", {}).get("event") == "auth.oauth.callback"
    ]
    assert [c.get("via") for c in callbacks] == ["approved_email"]
    assert [c.get("target_id") for c in callbacks] == [str(invite_id)]
    assert done.status_code == 302 and done.headers["location"] == "/"
    me = client.get("/api/v1/auth/me").json()
    assert me["email"] == "new@x.it" and me["role"] == "member"
    with store.repository() as repo:
        assert repo.get_invite(invite_id).accepted_at is not None


def test_stale_link_then_approved_email_signs_in(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    # The flow carries an invitation that was revoked and re-issued before
    # the callback; the live approval for the same address still applies.
    client, state, store = harness
    state.email = "new@x.it"
    old = _seed_invite(store, "new@x.it", "old-tok")
    client.post("/api/v1/auth/invites/probe", json={"token": "old-tok"})
    started = _start(client)
    with store.repository() as repo:
        repo.revoke_invite(old, datetime.now(UTC))
    _seed_invite(store, "new@x.it", "new-tok")

    done = _callback(client, started)
    assert done.status_code == 302 and done.headers["location"] == "/"
    assert client.get("/api/v1/auth/me").json()["email"] == "new@x.it"


def test_admin_invitation_is_not_redeemed_by_email(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, state, store = harness
    state.email = "boss@x.it"
    _seed_invite(store, "boss@x.it", "tok", role="admin")

    refused = _callback(client, _start(client))
    assert "error=not_approved" in refused.headers["location"]
    assert _users_with_email(store, "boss@x.it") == 0


def test_unapproved_email_redirect_names_provider_not_email(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, _, _ = harness
    refused = _callback(client, _start(client, "github"), "github")
    location = refused.headers["location"]
    assert location == "/login?error=not_approved&provider=github"
    assert "@" not in location


def test_second_sign_in_does_not_need_the_approval(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    client, state, store = harness
    state.email = "new@x.it"
    _seed_invite(store, "new@x.it", "tok")
    assert _callback(client, _start(client)).headers["location"] == "/"
    client.post("/api/v1/auth/logout")

    again = _callback(client, _start(client))
    assert again.status_code == 302 and again.headers["location"] == "/"
    assert _users_with_email(store, "new@x.it") == 1


def test_second_provider_after_approval_links_not_duplicates(
    harness: tuple[TestClient, StubState, AuthStore],
) -> None:
    # The callbacks run sequentially here (the real race is serialised by
    # BEGIN IMMEDIATE): the second finds the account the first created and
    # links to it (rule 3): one user.
    client, state, store = harness
    other = TestClient(client.app, raise_server_exceptions=False)
    state.email = "gh@x.it"
    state.github_emails = [{"email": "gh@x.it", "primary": True, "verified": True}]
    _seed_invite(store, "gh@x.it", "tok")

    first_start = _start(client)
    second_start = _start(other, "github")
    first = _callback(client, first_start)
    second = _callback(other, second_start, "github")

    assert first.headers["location"] == "/"
    assert second.headers["location"] == "/"
    assert _users_with_email(store, "gh@x.it") == 1
