"""Tier 5 — personal access tokens over the enforced HTTP surface (§4.10).

A browser session creates a token after re-authenticating, sees it once, lists
and revokes it. A script then sends it as ``Authorization: Bearer`` and acts
as its user, narrowed by its scopes: never on token management, passwords,
TOTP or administration, never on an operation no scope names. A request that
carries a token and the session cookie is refused, so neither credential can
act under the other's rules. The route-by-route proof is
``tests/unit/api/test_route_policy_coverage.py``; this file is the lifecycle.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api.app import create_app
from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.passwords import PasswordService
from ghsci.auth.ratelimit import LoginRateLimiter, RequestRateLimiter
from ghsci.auth.sessions import utcnow
from ghsci.storage.ids import AuthUserId, ProjectId
from ghsci.storage.sqlite._serde import to_timestamp_text
from ghsci.storage.sqlite.repositories.identity import SqliteIdentityRepository
from tests._support.auth_http import DEFAULT_PASSWORD, enroll_and_verify_totp
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane

pytestmark = pytest.mark.e2e

_SHAPE = re.compile(r"^ghsci_pat_[A-Za-z0-9]{12}_[A-Za-z0-9]{43}$")
_HASHER = PasswordService(max_concurrency=1)


@dataclass
class _World:
    app: FastAPI
    db: Path
    member_id: str
    project_id: str

    def session(self, email: str = "member@x.it") -> TestClient:
        client = TestClient(self.app, raise_server_exceptions=False)
        login = client.post(
            "/api/v1/auth/login", json={"email": email, "password": DEFAULT_PASSWORD}
        )
        assert login.status_code == 200, login.text
        return client

    def script(self, token: str) -> TestClient:
        """What a notebook is: no cookie jar worth the name, a bearer header."""
        return TestClient(
            self.app,
            raise_server_exceptions=False,
            headers={"Authorization": f"Bearer {token}"},
        )

    def sql(self, statement: str, *params: object) -> list[Any]:
        """A state no route produces (an hour-old MFA check, an expired token),
        or a column no route shows, on the identity store's own connection."""
        with self.app.state.auth_runtime.store.repository() as repo:
            cursor = repo._con.execute(statement, params)  # noqa: SLF001
            return list(cursor.fetchall())


def _user(
    app: FastAPI, email: str, *, role: str = "member", password: bool = True
) -> str:
    with app.state.auth_runtime.store.repository() as repo:
        user = repo.create_user(
            user_id=AuthUserId(uuid.uuid4()),
            email=email,
            email_normalized=email,
            email_verified=True,
            display_name=None,
            password_hash=_HASHER.hash(DEFAULT_PASSWORD) if password else None,
            role=role,  # type: ignore[arg-type]
            created_at=datetime.now(UTC),
        )
    return str(user.id)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[_World]:
    app = build_documentation_app(tmp_path)
    member_id = _user(app, "member@x.it")
    _user(app, "admin@x.it", role="admin")
    project = ProjectId(uuid.uuid4())
    app.state.control_plane.project_config.save_draft(
        project,
        name="Member's project",
        codename="memberproject",
        config={"name": "Member's project", "codename": "memberproject"},
        create_if_absent=True,
        owner_id=member_id,
    )
    yield _World(
        app=app,
        db=app.state.auth_runtime.store.path,
        member_id=member_id,
        project_id=str(project),
    )
    app.state.auth_runtime.store.close()


def _create(
    client: TestClient,
    *,
    scopes: tuple[str, ...] = ("projects:read",),
    password: str | None = DEFAULT_PASSWORD,
    **extra: object,
) -> Any:
    body: dict[str, object] = {"name": "notebook", "scopes": list(scopes), **extra}
    if password is not None:
        body["current_password"] = password
    return client.post("/api/v1/auth/tokens", json=body)


def _token(client: TestClient, **kwargs: Any) -> str:
    created = _create(client, **kwargs)
    assert created.status_code == 201, created.text
    raw: str = created.json()["token"]
    return raw


def _admin(world: _World) -> tuple[TestClient, str]:
    """A signed-in administrator, freshly TOTP-verified; returns the secret."""
    client = TestClient(world.app, raise_server_exceptions=False)
    client.post(
        "/api/v1/auth/login", json={"email": "admin@x.it", "password": DEFAULT_PASSWORD}
    )
    secret, _ = enroll_and_verify_totp(client)
    return client, secret


# --- creating ------------------------------------------------------------


def test_creating_a_token_needs_a_signed_in_browser_session(world: _World) -> None:
    anonymous = TestClient(world.app, raise_server_exceptions=False)
    assert _create(anonymous).status_code == 401

    raw = _token(world.session(), scopes=("projects:read", "workflows:run"))
    script = world.script(raw)
    for method, path in (
        ("GET", "/api/v1/auth/tokens"),
        ("POST", "/api/v1/auth/tokens"),
        ("DELETE", f"/api/v1/auth/tokens/{uuid.uuid4()}"),
    ):
        refused = script.request(
            method, path, json={"name": "x", "scopes": ["projects:read"]}
        )
        assert refused.status_code == 403, (method, path, refused.text)
        assert refused.json()["code"] == "token_not_accepted"


def test_a_member_confirms_with_their_password_and_sees_the_token_once(
    world: _World,
) -> None:
    client = world.session()
    missing = _create(client, password=None)
    assert missing.status_code == 401
    wrong = _create(client, password="not-the-password-at-all")
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "invalid_credentials"

    created = _create(client, scopes=("workflows:run", "projects:read"))
    assert created.status_code == 201, created.text
    assert created.headers["cache-control"] == "no-store"
    body = created.json()
    raw = body["token"]
    assert _SHAPE.match(raw)
    assert body["scopes"] == ["projects:read", "workflows:run"]
    assert body["prefix"] == raw[: len("ghsci_pat_") + 12]
    lifetime = datetime.fromisoformat(body["expires_at"]) - datetime.fromisoformat(
        body["created_at"]
    )
    assert lifetime == timedelta(days=90)
    assert body["last_used_at"] is None

    listed = client.get("/api/v1/auth/tokens")
    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "no-store"
    assert raw not in listed.text
    secret = raw.rsplit("_", 1)[1]
    assert secret not in listed.text
    [item] = listed.json()["items"]
    assert "token" not in item
    assert item["id"] == body["id"] and item["name"] == "notebook"
    assert listed.json()["reauthentication"] == "password"


def test_an_administrator_confirms_with_a_recent_authenticator_check(
    world: _World,
) -> None:
    client, totp_secret = _admin(world)
    assert (
        client.get("/api/v1/auth/tokens").json()["reauthentication"] == "authenticator"
    )
    assert _create(client, password=None).status_code == 201

    # An hour later the same session no longer counts as recent.
    world.sql(
        "UPDATE auth_session SET mfa_verified_at = ?",
        to_timestamp_text(utcnow() - timedelta(hours=2)),
    )
    refused = _create(client, password=DEFAULT_PASSWORD)
    assert refused.status_code == 403
    assert refused.json()["code"] == "recent_mfa_required"

    verify = client.post(
        "/api/v1/auth/totp/verify",
        json={"code": pyotp.TOTP(totp_secret).at(time.time() + 30)},
    )
    assert verify.status_code == 200, verify.text
    assert _create(client, password=None).status_code == 201


def test_an_account_with_no_password_cannot_confirm_a_new_token(world: _World) -> None:
    """Google or GitHub only: there is no recent re-authentication such an
    account can give, so it gets a refusal that says what to do, never a token
    on the strength of the session alone."""

    _user(world.app, "oauth@x.it", password=False)
    runtime = world.app.state.auth_runtime
    with runtime.store.repository() as repo:
        user = repo.get_user_by_email("oauth@x.it")
        assert user is not None
        raw = runtime.sessions.issue(
            repo, user, state="active", now=utcnow(), client_ip=None, user_agent=None
        )
    client = TestClient(world.app, raise_server_exceptions=False)
    client.cookies.set(runtime.settings.cookie_name, raw)
    assert client.get("/api/v1/auth/tokens").json()["reauthentication"] == "unavailable"
    refused = _create(client, password=None)
    assert refused.status_code == 403
    assert refused.json()["code"] == "password_required"


@pytest.mark.parametrize("days", [0, -5, 366])
def test_expiry_is_bounded(world: _World, days: int) -> None:
    refused = _create(world.session(), expires_in_days=days)
    assert refused.status_code == 400, refused.text


def test_expiry_can_be_as_long_as_the_ceiling(world: _World) -> None:
    body = _create(world.session(), expires_in_days=365).json()
    lifetime = datetime.fromisoformat(body["expires_at"]) - datetime.fromisoformat(
        body["created_at"]
    )
    assert lifetime == timedelta(days=365)


def test_the_raw_token_is_never_at_rest(world: _World) -> None:
    raw = _token(world.session())
    secret = raw.rsplit("_", 1)[1]
    for path in world.db.parent.glob(f"{world.db.name}*"):
        content = path.read_bytes()
        assert raw.encode() not in content, path
        assert secret.encode() not in content, path


# --- using ---------------------------------------------------------------


def test_a_token_acts_as_its_user_narrowed_by_its_scopes(world: _World) -> None:
    session = world.session()
    reader = world.script(_token(session, scopes=("projects:read",)))
    draft = f"/api/v1/projects/{world.project_id}/draft"
    assert reader.get(draft).status_code == 200
    listed = {row["project_id"] for row in reader.get("/api/v1/projects").json()}
    assert listed == {world.project_id}

    edit = reader.put(draft, json={"name": "renamed", "codename": "memberproject"})
    assert edit.status_code == 403
    assert edit.json()["code"] == "token_not_accepted"

    run = reader.post(f"/api/v1/projects/{world.project_id}/workflow-runs", json={})
    assert run.status_code == 403
    assert run.json()["code"] == "insufficient_scope"
    assert run.json()["context"] == {"required_scope": "workflows:run"}
    challenge = run.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in challenge
    assert 'scope="workflows:run"' in challenge

    runner = world.script(_token(session, scopes=("workflows:run",)))
    read = runner.get(draft)
    assert read.status_code == 403
    assert read.json()["context"] == {"required_scope": "projects:read"}


def test_a_token_can_never_manage_credentials_or_administer(world: _World) -> None:
    """Even an administrator's token, with every scope."""

    client, _ = _admin(world)
    script = world.script(
        _token(client, scopes=("projects:read", "workflows:run"), password=None)
    )
    for method, path, body in (
        ("POST", "/api/v1/auth/password", {"new_password": "x" * 20}),
        ("POST", "/api/v1/auth/totp/enroll", {}),
        ("POST", "/api/v1/auth/totp/verify", {"code": "123456"}),
        ("GET", "/api/v1/auth/me", None),
        ("PATCH", "/api/v1/auth/me/preferences", {"ui_language": None}),
        ("GET", "/api/v1/admin/users", None),
        ("POST", "/api/v1/admin/invites", {"email": "n@x.it", "role": "member"}),
        ("GET", "/api/v1/system/storage", None),
        ("POST", "/api/v1/system/reset", {"confirm": "DELETE EVERYTHING"}),
        ("POST", "/api/v1/uploads", None),
    ):
        refused = script.request(method, path, json=body)
        assert refused.status_code == 403, (method, path, refused.text)
        assert refused.json()["code"] == "token_not_accepted", (method, path)


def test_a_token_request_binds_its_user_as_the_principal(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a storage adapter scoping a transaction reads (``ghsci.principal``):
    bound by the token's funnel as by the session's, so no token request is
    scoped by nobody."""

    from ghsci.api import auth_dependencies

    bound: list[str] = []
    monkeypatch.setattr(auth_dependencies, "set_request_principal", bound.append)
    script = world.script(_token(world.session()))
    bound.clear()
    assert script.get(f"/api/v1/projects/{world.project_id}/draft").status_code == 200
    assert bound == [world.member_id]


def test_a_request_with_a_cookie_and_a_token_is_refused(world: _World) -> None:
    """Whichever is valid. Choosing one would put a token under the cookie's
    rules or the cookie under the token's; refusing keeps each with its own."""

    session = world.session()
    raw = _token(session)
    draft = f"/api/v1/projects/{world.project_id}/draft"
    for bearer in (raw, "ghsci_pat_" + "x" * 12 + "_" + "y" * 43):
        for method, path in (("GET", draft), ("GET", "/api/v1/auth/tokens")):
            both = session.request(
                method, path, headers={"Authorization": f"Bearer {bearer}"}
            )
            assert both.status_code == 400, (path, both.text)
            assert both.json()["code"] == "ambiguous_credentials"
            assert 'error="invalid_request"' in both.headers["www-authenticate"]
    # Either alone still works.
    assert session.get(draft).status_code == 200
    assert world.script(raw).get(draft).status_code == 200


def test_cross_site_mutations_are_refused_with_a_token_too(world: _World) -> None:
    """The origin guard has no carve-out for bearer requests: a script sends no
    `Origin` and passes it; a page on another site is refused either way."""

    script = world.script(_token(world.session(), scopes=("workflows:run",)))
    refused = script.post(
        f"/api/v1/projects/{world.project_id}/workflow-runs",
        json={},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert refused.status_code == 403
    assert refused.json()["code"] == "cross_origin_rejected"


def test_every_bad_token_is_one_401(world: _World) -> None:
    raw = _token(world.session())
    public_id = raw[len("ghsci_pat_") : len("ghsci_pat_") + 12]
    expired = _token(world.session())
    world.sql(
        "UPDATE auth_personal_access_token SET expires_at = ? WHERE public_id = ?",
        to_timestamp_text(utcnow() - timedelta(seconds=1)),
        expired[len("ghsci_pat_") : len("ghsci_pat_") + 12],
    )
    draft = f"/api/v1/projects/{world.project_id}/draft"
    bodies = []
    for bad in (
        "nonsense",
        "ghsci_pat_" + "x" * 12 + "_" + "y" * 43,
        f"ghsci_pat_{public_id}_" + "y" * 43,
        expired,
    ):
        response = world.script(bad).get(draft)
        assert response.status_code == 401, bad
        assert response.headers["www-authenticate"] == 'Bearer error="invalid_token"'
        bodies.append(
            {
                k: v
                for k, v in response.json().items()
                if k not in ("request_id", "trace_id")
            }
        )
    assert all(body == bodies[0] for body in bodies)
    assert bodies[0]["code"] == "invalid_credentials"


def test_last_use_is_recorded_but_not_on_every_request(world: _World) -> None:
    session = world.session()
    raw = _token(session)
    script = world.script(raw)
    draft = f"/api/v1/projects/{world.project_id}/draft"
    assert script.get(draft).status_code == 200
    [first] = world.sql("SELECT last_used_at FROM auth_personal_access_token")
    assert first[0] is not None
    for _ in range(3):
        assert script.get(draft).status_code == 200
    assert world.sql("SELECT last_used_at FROM auth_personal_access_token") == [first]
    [item] = session.get("/api/v1/auth/tokens").json()["items"]
    assert item["last_used_at"] is not None


def test_each_token_and_each_user_has_a_rate_limit(world: _World) -> None:
    runtime = world.app.state.auth_runtime
    world.app.state.auth_runtime = dataclasses.replace(
        runtime,
        limiter_token=RequestRateLimiter(max_requests=2, window_s=60),
        limiter_token_user=RequestRateLimiter(max_requests=3, window_s=60),
    )
    session = world.session()
    first = world.script(_token(session))
    second = world.script(_token(session))
    draft = f"/api/v1/projects/{world.project_id}/draft"
    assert [first.get(draft).status_code for _ in range(3)] == [200, 200, 429]
    limited = first.get(draft)
    assert limited.json()["code"] == "rate_limited"
    assert int(limited.headers["retry-after"]) >= 1
    # A second token of the same user has its own budget, but not the user's.
    assert [second.get(draft).status_code for _ in range(2)] == [200, 429]
    # The cookie is not counted: nothing about sessions changes.
    assert session.get(draft).status_code == 200


def test_failed_tokens_back_off_their_source(world: _World) -> None:
    runtime = world.app.state.auth_runtime
    world.app.state.auth_runtime = dataclasses.replace(
        runtime, limiter_token_failures=LoginRateLimiter(max_failures=2, window_s=900)
    )
    raw = _token(world.session())
    draft = f"/api/v1/projects/{world.project_id}/draft"
    guess = world.script("ghsci_pat_" + "x" * 12 + "_" + "y" * 43)
    assert [guess.get(draft).status_code for _ in range(2)] == [401, 401]
    assert world.script(raw).get(draft).status_code == 429


# --- ending --------------------------------------------------------------


def test_revocation_takes_effect_on_the_next_request(world: _World) -> None:
    session = world.session()
    created = _create(session).json()
    script = world.script(created["token"])
    draft = f"/api/v1/projects/{world.project_id}/draft"
    assert script.get(draft).status_code == 200

    assert session.delete(f"/api/v1/auth/tokens/{created['id']}").status_code == 204
    assert script.get(draft).status_code == 401
    assert session.get("/api/v1/auth/tokens").json()["items"] == []
    again = session.delete(f"/api/v1/auth/tokens/{created['id']}")
    assert again.status_code == 404
    assert again.json()["code"] == "token_not_found"

    # Nobody revokes another account's token, and cannot tell it exists.
    _user(world.app, "other@x.it")
    theirs = _create(world.session("other@x.it")).json()
    refused = session.delete(f"/api/v1/auth/tokens/{theirs['id']}")
    assert refused.status_code == 404
    assert world.script(theirs["token"]).get("/api/v1/projects").status_code == 200


def test_disabling_the_user_ends_their_tokens_for_good(world: _World) -> None:
    script = world.script(_token(world.session()))
    admin, _ = _admin(world)
    disabled = admin.patch(
        f"/api/v1/admin/users/{world.member_id}", json={"status": "disabled"}
    )
    assert disabled.status_code == 200, disabled.text
    assert script.get("/api/v1/projects").status_code == 401
    enabled = admin.patch(
        f"/api/v1/admin/users/{world.member_id}", json={"status": "active"}
    )
    assert enabled.status_code == 200, enabled.text
    assert script.get("/api/v1/projects").status_code == 401


def test_signing_out_ends_the_session_not_the_tokens(world: _World) -> None:
    """A token outlives the browser session that made it — that is what it is
    for; it ends when it expires or is revoked. Logout ignores a bearer
    header, as the public routes do, so a script cannot end its token there
    either."""

    session = world.session()
    script = world.script(_token(session))
    assert script.post("/api/v1/auth/logout").status_code == 204
    assert script.get("/api/v1/projects").status_code == 200
    assert session.post("/api/v1/auth/logout").status_code == 204
    assert script.get("/api/v1/projects").status_code == 200


def test_changing_the_password_ends_every_token(world: _World) -> None:
    session = world.session()
    script = world.script(_token(session))
    changed = session.post(
        "/api/v1/auth/password",
        json={
            "current_password": DEFAULT_PASSWORD,
            "new_password": "another-long-passphrase-7",
        },
    )
    assert changed.status_code == 204, changed.text
    assert script.get("/api/v1/projects").status_code == 401


# --- the trail -----------------------------------------------------------


def _events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [
        record.audit  # type: ignore[attr-defined]
        for record in caplog.records
        if record.name == "ghsci.auth.audit"
        and getattr(record, "audit", {}).get("event") == name
    ]


def test_the_audit_trail_names_the_token_and_its_user(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    session = world.session()
    created = _create(session).json()
    script = world.script(created["token"])
    draft = f"/api/v1/projects/{world.project_id}/draft"
    script.get(draft)
    script.get(draft)
    script.post(f"/api/v1/projects/{world.project_id}/workflow-runs", json={})
    session.delete(f"/api/v1/auth/tokens/{created['id']}")
    script.get(draft)

    keyed = {"actor_id": world.member_id, "token_id": created["id"]}
    [create] = _events(caplog, "auth.token.create")
    assert keyed.items() <= create.items() and create["scopes"] == "projects:read"
    uses = _events(caplog, "auth.token.use")
    # The first use, once; not every request.
    successes = [use for use in uses if use["outcome"] == "success"]
    assert len(successes) == 1 and keyed.items() <= successes[0].items()
    assert successes[0]["operation"] == "GET /api/v1/projects/{project_id}/draft"
    [denied] = [use for use in uses if use["outcome"] == "denied"]
    assert keyed.items() <= denied.items() and denied["reason"] == "insufficient_scope"
    [failed] = [use for use in uses if use["outcome"] == "failure"]
    assert keyed.items() <= failed.items() and failed["reason"] == "revoked"
    [revoke] = _events(caplog, "auth.token.revoke")
    assert keyed.items() <= revoke.items()

    everything = (
        json.dumps([record.__dict__ for record in caplog.records], default=str)
        + caplog.text
    )
    assert created["token"] not in everything
    assert created["token"].rsplit("_", 1)[1] not in everything


# --- auth disabled -------------------------------------------------------


def test_with_auth_disabled_tokens_are_not_offered_and_the_header_is_ignored(
    tmp_path: Path,
) -> None:
    """`disabled` trusts its caller and has no accounts: a credential names
    nobody, so the header is ignored exactly as the session cookie is."""

    with duckdb_backend(tmp_path) as backend:
        client = TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path)),
            raise_server_exceptions=False,
        )
        assert client.get("/api/v1/auth/tokens").status_code == 404
        plain = client.get("/api/v1/projects")
        for bearer in ("ghsci_pat_" + "x" * 12 + "_" + "y" * 43, "nonsense"):
            sent = client.get(
                "/api/v1/projects", headers={"Authorization": f"Bearer {bearer}"}
            )
            assert (sent.status_code, sent.json()) == (plain.status_code, plain.json())


def test_the_identity_store_holds_the_token_table(world: _World) -> None:
    """Same database, same port as users and sessions (§3 D1)."""

    with world.app.state.auth_runtime.store.repository() as repo:
        assert isinstance(repo, SqliteIdentityRepository)
        assert repo.list_access_tokens(AuthUserId(uuid.UUID(world.member_id))) == []
