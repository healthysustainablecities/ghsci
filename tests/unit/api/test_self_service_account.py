"""Tier 2 — what the signed-in user can do about their own data (SEC-6).

``POST /api/v1/auth/me/export`` (a copy of what the app holds about them),
``GET /api/v1/auth/me/deletion`` (what closing the account would do) and
``DELETE /api/v1/auth/me`` (closing it), plus the public
``GET /api/v1/privacy`` the notice is rendered from.

Over a bare app holding only the routers under test, the real identity store
and the real account-deletion service. The project tier is a stand-in: the
freeze reads project ids from it and nothing else, and the real DuckDB tier
needs the spatial extension, which a unit test must not.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from ghsci.api.account_deletion import AccountDeletionService
from ghsci.api.app import build_auth_runtime
from ghsci.api.db_gate import DbExecutionGate
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.api.errors import (
    ProblemError,
    problem_error_handler,
    register_static_problem_handlers,
    request_validation_handler,
)
from ghsci.api.maintenance_coordinator import MaintenanceCoordinator
from ghsci.api.origin_guard import OriginGuardMiddleware
from ghsci.api.routes.account import router as account_router
from ghsci.api.routes.admin import router as admin_router
from ghsci.api.routes.auth import router as auth_router
from ghsci.api.routes.privacy import router as privacy_router
from ghsci.settings.deployment import AuthSettings, DeploymentConfig
from ghsci.storage.ids import AuthInviteId, AuthUserId, ProjectId
from ghsci.storage.interfaces.identity import (
    AccessRequest,
    AuthUser,
    PersonalAccessToken,
)
from ghsci.storage.interfaces.project_config import ProjectRecord
from ghsci.storage.sqlite.auth_store import AuthStore
from tests._support.auth_http import DEFAULT_PASSWORD, enroll_and_verify_totp
from tests._support.identity import auth_store
from tests._support.workflow_plane import make_control_plane

pytestmark = pytest.mark.unit


# --- a bare app ----------------------------------------------------------


class _Backend:
    """The project tier; the projects themselves live in the control plane."""


def _settings(tmp_path: Path, **overrides: Any) -> AuthSettings:
    return documentation_auth_settings(tmp_path / ".auth-enforced").model_copy(
        update=overrides
    )


def _app(
    store: AuthStore,
    settings: AuthSettings,
    *,
    deployment: DeploymentConfig | None = None,
    backend: _Backend | None = None,
) -> FastAPI:
    app = FastAPI()
    register_static_problem_handlers(app)
    app.add_exception_handler(ProblemError, problem_error_handler)
    app.add_exception_handler(RequestValidationError, request_validation_handler)
    project_tier = backend or _Backend()
    app.state.auth_runtime = build_auth_runtime(settings, store)
    app.state.backend = project_tier
    app.state.deployment = deployment
    app.state.maintenance = MaintenanceCoordinator()
    app.state.db_gate = DbExecutionGate(max_pending=4, admission_timeout_s=2.0)
    # The settings' sentinel sits in the test's tmp_path.
    app.state.control_plane = make_control_plane(settings.sentinel_path.parent)
    app.state.account_deletion_service = AccountDeletionService(
        backend=project_tier,  # type: ignore[arg-type]
        control_plane=app.state.control_plane,
        auth_store=store,
        deployment=deployment,
        projects=None,
    )
    app.include_router(auth_router)
    app.include_router(account_router)
    app.include_router(admin_router)
    app.include_router(privacy_router)
    return app


@pytest.fixture
def store(tmp_path: Path) -> Iterator[AuthStore]:
    with auth_store(tmp_path) as opened:
        yield opened


def _user(
    app: FastAPI,
    email: str,
    *,
    role: str = "member",
    password: str | None = DEFAULT_PASSWORD,
) -> AuthUser:
    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        user: AuthUser = repo.create_user(
            user_id=AuthUserId(uuid.uuid4()),
            email=email,
            email_normalized=email,
            email_verified=True,
            display_name="Ada",
            password_hash=None
            if password is None
            else runtime.passwords.hash(password),
            role=role,  # type: ignore[arg-type]
            created_at=datetime.now(UTC),
        )
    return user


def _sign_in(client: TestClient, email: str) -> None:
    response = client.post(
        "/api/v1/auth/login", json={"email": email, "password": DEFAULT_PASSWORD}
    )
    assert response.status_code == 200, response.text
    if response.json()["mfa_required"]:
        enroll_and_verify_totp(client)


def _session_cookie(client: TestClient, user: AuthUser, *, signed_in: datetime) -> None:
    """A session that began at ``signed_in`` — how a provider-only account is
    signed in here, without a provider."""

    app: Any = client.app
    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        raw = runtime.sessions.issue(
            repo,
            user,
            state="active",
            now=signed_in,
            client_ip="198.51.100.7",
            user_agent="pytest",
        )
    client.cookies.set(runtime.settings.cookie_name, raw)


def _owned(app: FastAPI, user: AuthUser, *names: str) -> list[ProjectRecord]:
    return [
        app.state.control_plane.project_config.save_draft(
            ProjectId(uuid.uuid4()),
            name=name,
            codename=name.lower().replace(" ", "_"),
            config={},
            create_if_absent=True,
            owner_id=str(user.id),
        )
        for name in names
    ]


def _deployment(tmp_path: Path, **privacy: Any) -> DeploymentConfig:
    return DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path / "data"),
                "project_db_dir": str(tmp_path / "data" / "projects"),
                "uploads_dir": str(tmp_path / "data" / "uploads"),
            },
            "privacy": privacy,
        }
    )


# --- the export ----------------------------------------------------------


def test_the_export_is_what_the_app_holds_about_the_caller(
    tmp_path: Path, store: AuthStore
) -> None:
    deployment = _deployment(tmp_path)
    backend = _Backend()
    app = _app(store, _settings(tmp_path), deployment=deployment, backend=backend)
    client = TestClient(app)
    admin = _user(app, "admin@example.org", role="admin")
    someone = _user(app, "someone@example.org")
    _owned(app, admin, "Lisbon")
    _owned(app, someone, "Not Mine")
    upload = Path(deployment.storage.uploads_dir or "") / "u" / str(admin.id)
    upload.mkdir(parents=True)
    (upload / "boundary.geojson").write_text('{"type": "FeatureCollection"}')
    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        repo.create_invite(
            invite_id=AuthInviteId(uuid.uuid4()),
            email_normalized="invitee@example.org",
            token_hash="invite-token-hash",
            role="member",
            purpose="invite",
            invited_by=admin.id,
            created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        repo.admit_access_request(
            AccessRequest(
                id=str(uuid.uuid4()),
                email="admin@example.org",
                email_normalized="admin@example.org",
                note="I run the Lisbon study",
                created_at=datetime.now(UTC) - timedelta(days=40),
            ),
            max_pending=10,
        )
    _sign_in(client, "admin@example.org")

    response = client.post("/api/v1/auth/me/export")

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert 'filename="ghsci-my-data-' in disposition
    export = response.json()
    assert export["account"]["email"] == "admin@example.org"
    assert export["account"]["sign_in_methods"] == ["password"]
    assert export["account"]["totp_confirmed_at"] is not None
    assert export["account"]["recovery_codes_unused"] == 10
    # The login session (rotated away at TOTP verification) is gone; the one
    # making this request is marked as such.
    assert [s["current"] for s in export["sessions"]] == [True]
    assert [i["email"] for i in export["invites_sent"]] == ["invitee@example.org"]
    assert [r["note"] for r in export["access_requests"]] == ["I run the Lisbon study"]
    assert [p["name"] for p in export["projects"]] == ["Lisbon"]
    assert [u["name"] for u in export["uploads"]] == ["boundary.geojson"]
    assert export["uploads"][0]["size_bytes"] == len('{"type": "FeatureCollection"}')
    # Security events live in the system journal, not in this database, and
    # the file says so rather than pretending to be complete.
    assert export["audit_log"]["included"] is False


def test_no_secret_hash_or_token_reaches_the_export(
    tmp_path: Path, store: AuthStore
) -> None:
    app = _app(store, _settings(tmp_path))
    client = TestClient(app)
    admin = _user(app, "admin@example.org", role="admin")
    _sign_in(client, "admin@example.org")

    body = client.post("/api/v1/auth/me/export").text

    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        user = repo.get_user(admin.id)
        sessions = repo.list_sessions_for_user(admin.id)
        credential = repo.get_totp_credential(admin.id)
        codes = [
            row["code_hash"]
            for row in repo._con.execute(  # noqa: SLF001 - the stored hashes
                "SELECT code_hash FROM auth_recovery_code WHERE user_id = ?",
                (str(admin.id),),
            )
        ]
    assert credential is not None and codes and sessions
    forbidden = [
        user.password_hash,
        credential.secret_ciphertext.hex(),
        *codes,
        *(s.id_hash for s in sessions),
        *(s.ip_hash for s in sessions if s.ip_hash),
        *(s.user_agent_hash for s in sessions if s.user_agent_hash),
        client.cookies.get(runtime.settings.cookie_name),
    ]
    leaked = [value for value in forbidden if value and value in body]
    assert not leaked
    for key in ("password_hash", "token_hash", "secret", "code_hash", "ip_hash"):
        assert f'"{key}"' not in body


def test_the_export_lists_access_tokens_by_their_metadata_only(
    tmp_path: Path, store: AuthStore
) -> None:
    """Revoked ones too, until the sweep: the store still holds them. Never
    the keyed hash, nor the public id a token carries inside it."""

    app = _app(store, _settings(tmp_path))
    client = TestClient(app)
    member = _user(app, "member@example.org")
    now = datetime.now(UTC)
    tokens = [
        PersonalAccessToken(
            id=str(uuid.uuid4()),
            public_id=public_id,
            user_id=member.id,
            name=name,
            scopes=("projects:read",),
            generation=1,
            created_at=now,
            expires_at=now + timedelta(days=90),
        )
        for public_id, name in (("pubexport0001", "notebook"), ("pubexport0002", "old"))
    ]
    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        for token in tokens:
            repo.create_access_token(
                token, secret_hmac=f"mac-{token.public_id}", max_live=50
            )
        repo.revoke_access_token(member.id, tokens[1].id, at=now)
    _sign_in(client, "member@example.org")

    response = client.post("/api/v1/auth/me/export")

    assert response.status_code == 200, response.text
    listed = {t["name"]: t for t in response.json()["access_tokens"]}
    assert set(listed) == {"notebook", "old"}
    assert listed["notebook"]["scopes"] == ["projects:read"]
    assert listed["notebook"]["revoked_at"] is None
    assert listed["old"]["revoked_at"] is not None
    for token in tokens:
        assert token.public_id not in response.text
        assert f"mac-{token.public_id}" not in response.text
        assert token.id not in response.text


def test_the_export_and_closing_need_a_session(
    tmp_path: Path, store: AuthStore
) -> None:
    client = TestClient(_app(store, _settings(tmp_path)))
    assert client.post("/api/v1/auth/me/export").status_code == 401
    closing = client.request(
        "DELETE", "/api/v1/auth/me", json={"confirm_email": "a@example.org"}
    )
    assert closing.status_code == 401


def test_the_export_is_not_a_link_another_site_can_follow(
    tmp_path: Path, store: AuthStore
) -> None:
    """Each export is counted against the account's hourly allowance. A GET
    could be triggered by a link or an image on another site; a POST from
    another site is refused before it is counted."""
    app = _app(store, _settings(tmp_path, data_export_max_per_account_per_hour=1))
    app.add_middleware(OriginGuardMiddleware, public_base_url=None)
    client = TestClient(app)
    _user(app, "member@example.org")
    _sign_in(client, "member@example.org")

    assert client.get("/api/v1/auth/me/export").status_code == 405
    refused = client.post(
        "/api/v1/auth/me/export", headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert refused.status_code == 403, refused.text
    # Neither spent the one export the account has this hour.
    assert client.post("/api/v1/auth/me/export").status_code == 200


def test_the_export_is_rate_limited_per_account(
    tmp_path: Path, store: AuthStore
) -> None:
    app = _app(store, _settings(tmp_path, data_export_max_per_account_per_hour=2))
    client = TestClient(app)
    _user(app, "member@example.org")
    _sign_in(client, "member@example.org")

    statuses = [client.post("/api/v1/auth/me/export").status_code for _ in range(3)]

    assert statuses == [200, 200, 429]
    other = TestClient(app)
    _user(app, "other@example.org")
    _sign_in(other, "other@example.org")
    assert other.post("/api/v1/auth/me/export").status_code == 200


# --- closing the account ---------------------------------------------------


def test_the_preview_says_what_deletion_takes_and_what_it_asks_for(
    tmp_path: Path, store: AuthStore
) -> None:
    backend = _Backend()
    app = _app(
        store,
        _settings(tmp_path),
        deployment=_deployment(tmp_path, backup_retention_days=14),
        backend=backend,
    )
    member = TestClient(app)
    user = _user(app, "member@example.org")
    _owned(app, user, "Lisbon", "Porto")
    _sign_in(member, "member@example.org")

    preview = member.get("/api/v1/auth/me/deletion").json()

    assert preview == {
        "projects": 2,
        "reauthentication": "password",
        "reauthenticated": False,
        "last_admin": False,
        "backup_retention_days": 14,
    }

    admin = TestClient(app)
    _user(app, "admin@example.org", role="admin")
    _sign_in(admin, "admin@example.org")
    assert admin.get("/api/v1/auth/me/deletion").json() | {"projects": 0} == {
        "projects": 0,
        "reauthentication": "authenticator",
        "reauthenticated": True,
        "last_admin": True,
        "backup_retention_days": 14,
    }


def test_a_member_closes_their_own_account_with_their_password(
    tmp_path: Path, store: AuthStore
) -> None:
    backend = _Backend()
    app = _app(store, _settings(tmp_path), backend=backend)
    client = TestClient(app)
    user = _user(app, "member@example.org")
    project = _owned(app, user, "Lisbon")[0]
    now = datetime.now(UTC)
    token = PersonalAccessToken(
        id=str(uuid.uuid4()),
        public_id="pubclosing001",
        user_id=user.id,
        name="notebook",
        scopes=("projects:read",),
        generation=1,
        created_at=now,
        expires_at=now + timedelta(days=90),
    )
    with app.state.auth_runtime.store.repository() as repo:
        repo.create_access_token(token, secret_hmac="mac", max_live=50)
    _sign_in(client, "member@example.org")

    wrong = client.request(
        "DELETE",
        "/api/v1/auth/me",
        json={"confirm_email": "member@example.org", "current_password": "nope"},
    )
    assert wrong.status_code == 401
    mistyped = client.request(
        "DELETE",
        "/api/v1/auth/me",
        json={
            "confirm_email": "someone-else@example.org",
            "current_password": DEFAULT_PASSWORD,
        },
    )
    assert mistyped.status_code == 400
    assert mistyped.json()["code"] == "confirmation_mismatch"

    response = client.request(
        "DELETE",
        "/api/v1/auth/me",
        json={
            "confirm_email": " Member@Example.org ",
            "current_password": DEFAULT_PASSWORD,
        },
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["status"] == "frozen"
    assert body["projects_total"] == 1
    assert body["cancellable"] is False
    # The same freeze the administrator's route performs: disabled, signed out,
    # its projects captured for the durable ledger — and the actor is the
    # account itself.
    assert client.get("/api/v1/auth/me").status_code == 401
    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        assert repo.get_user(user.id).status == "disabled"
        operation = repo.active_user_deletion(user.id)
        assert operation is not None and operation.actor_user_id == user.id
        assert [p.project_id for p in repo.captured_projects(operation.id)] == [
            str(project.id)
        ]
        # A script acting as the account stops with it.
        found = repo.resolve_access_token(token.public_id)
        assert found is not None and found[0].revoked_at is not None


def test_wrong_passwords_back_off(tmp_path: Path, store: AuthStore) -> None:
    app = _app(store, _settings(tmp_path, login_rate_limit_account_attempts=2))
    client = TestClient(app)
    _user(app, "member@example.org")
    _sign_in(client, "member@example.org")

    statuses = [
        client.request(
            "DELETE",
            "/api/v1/auth/me",
            json={"confirm_email": "member@example.org", "current_password": "x"},
        ).status_code
        for _ in range(3)
    ]

    assert statuses == [401, 401, 429]


def test_wrong_current_passwords_back_off_on_password_change(
    tmp_path: Path, store: AuthStore
) -> None:
    # The same password oracle as a login: a stolen session must not get
    # unlimited guesses at the account's password here.
    app = _app(store, _settings(tmp_path, login_rate_limit_account_attempts=2))
    client = TestClient(app)
    _user(app, "member@example.org")
    _sign_in(client, "member@example.org")

    statuses = [
        client.post(
            "/api/v1/auth/password",
            json={"current_password": "x", "new_password": "a brand new passphrase"},
        ).status_code
        for _ in range(3)
    ]

    assert statuses == [401, 401, 429]


def test_an_administrator_needs_recent_mfa_and_cannot_be_the_last(
    tmp_path: Path, store: AuthStore
) -> None:
    app = _app(store, _settings(tmp_path))
    client = TestClient(app)
    admin = _user(app, "admin@example.org", role="admin")
    _sign_in(client, "admin@example.org")
    body = {"confirm_email": "admin@example.org"}

    last = client.request("DELETE", "/api/v1/auth/me", json=body)
    assert last.status_code == 409
    assert last.json()["code"] == "last_active_admin"

    _user(app, "second@example.org", role="admin")
    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        (session,) = repo.list_sessions_for_user(admin.id)
        repo.record_mfa_verified(session.id_hash, datetime.now(UTC) - timedelta(days=1))
    stale = client.request("DELETE", "/api/v1/auth/me", json=body)
    assert stale.status_code == 403
    assert stale.json()["code"] == "recent_mfa_required"

    with runtime.store.repository() as repo:
        repo.record_mfa_verified(session.id_hash, datetime.now(UTC))
    assert client.request("DELETE", "/api/v1/auth/me", json=body).status_code == 202


def test_a_provider_only_account_must_have_signed_in_recently(
    tmp_path: Path, store: AuthStore
) -> None:
    app = _app(store, _settings(tmp_path))
    user = _user(app, "oauth@example.org", password=None)
    body = {"confirm_email": "oauth@example.org"}

    stale = TestClient(app)
    _session_cookie(stale, user, signed_in=datetime.now(UTC) - timedelta(hours=3))
    assert stale.get("/api/v1/auth/me/deletion").json()["reauthentication"] == "sign_in"
    refused = stale.request("DELETE", "/api/v1/auth/me", json=body)
    assert refused.status_code == 403
    assert refused.json()["code"] == "recent_sign_in_required"

    fresh = TestClient(app)
    _session_cookie(fresh, user, signed_in=datetime.now(UTC))
    assert fresh.request("DELETE", "/api/v1/auth/me", json=body).status_code == 202


def test_the_console_closes_an_account_through_the_same_freeze(
    tmp_path: Path, store: AuthStore
) -> None:
    """``DELETE /admin/users/{id}`` and ``DELETE /auth/me`` share
    ``freeze_account``: the administrator's route still freezes the target
    and records the administrator as the actor, and still refuses itself."""

    backend = _Backend()
    app = _app(store, _settings(tmp_path), backend=backend)
    client = TestClient(app)
    admin = _user(app, "admin@example.org", role="admin")
    member = _user(app, "member@example.org")
    _owned(app, member, "Lisbon")
    _sign_in(client, "admin@example.org")

    own = client.request(
        "DELETE",
        f"/api/v1/admin/users/{admin.id}",
        json={"confirm_email": "admin@example.org"},
    )
    assert own.status_code == 409
    assert own.json()["code"] == "self_deletion"

    response = client.request(
        "DELETE",
        f"/api/v1/admin/users/{member.id}",
        json={"confirm_email": "member@example.org"},
    )

    assert response.status_code == 202, response.text
    assert response.json()["projects_total"] == 1
    runtime = app.state.auth_runtime
    with runtime.store.repository() as repo:
        operation = repo.active_user_deletion(member.id)
        assert operation is not None and operation.actor_user_id == admin.id
        assert repo.get_user(member.id).status == "disabled"


# --- the notice's facts ------------------------------------------------------


def test_the_notice_states_what_the_operator_set_and_nothing_else(
    tmp_path: Path, store: AuthStore
) -> None:
    deployment = _deployment(
        tmp_path,
        controller_name="Example University",
        controller_contact="privacy@example.org",
        log_retention_days=14,
    )
    app = _app(
        store,
        _settings(tmp_path, access_request_retention_days=30),
        deployment=deployment,
    )

    # Public: the people the access-request form asks for an address have no
    # account to read it with.
    notice = TestClient(app).get("/api/v1/privacy").json()

    assert notice["operator"] == {
        "controller_name": "Example University",
        "controller_contact": "privacy@example.org",
        "dpo_contact": None,
        "hosting_provider": None,
        "supervisory_authority": None,
        "legal_basis": None,
        "third_country_transfers": None,
        "log_retention_days": 14,
        "access_log_addresses": None,
        "backup_retention_days": None,
    }
    assert notice["accounts"] is True
    assert notice["access_requests"] is True
    assert notice["oauth_providers"] == []
    assert notice["mail_delivery"] == "manual"
    retention = notice["retention"]
    assert retention["access_request_retention_days"] == 30
    assert retention["session_idle_ttl_s"] == 7 * 24 * 3600
    assert retention["expired_session_sweep_s"] == 900
    assert notice["geocoder"] == "nominatim.openstreetmap.org"


def test_without_accounts_the_notice_has_no_account_retention(
    tmp_path: Path,
) -> None:
    app = FastAPI()
    app.include_router(privacy_router)

    notice = TestClient(app).get("/api/v1/privacy").json()

    assert notice["accounts"] is False
    assert notice["retention"] is None
    assert notice["mail_delivery"] is None
    assert set(notice["operator"].values()) == {None}


def test_privacy_settings_come_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GHSCI_PRIVACY__CONTROLLER_NAME", "Example University")
    monkeypatch.setenv("GHSCI_PRIVACY__BACKUP_RETENTION_DAYS", "56")
    privacy = DeploymentConfig().privacy
    assert privacy.controller_name == "Example University"
    assert privacy.backup_retention_days == 56
    assert privacy.dpo_contact is None
