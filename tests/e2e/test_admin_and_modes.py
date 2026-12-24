"""Tier 5 — §4.0/§9.4: bootstrap-mode 503, admin surface, last-admin guard."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.app import create_app
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.auth.passwords import PasswordService
from ghsci.storage.ids import AuthUserId
from ghsci.storage.sqlite.auth_store import AuthStore
from tests._support.auth_http import DEFAULT_PASSWORD, enroll_and_verify_totp
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane

pytestmark = pytest.mark.e2e


def _admin(store: AuthStore, email: str) -> str:
    hasher = PasswordService(max_concurrency=1)
    with store.repository() as repo:
        user = repo.create_user(
            user_id=AuthUserId(uuid.uuid4()),
            email=email,
            email_normalized=email,
            email_verified=True,
            display_name=None,
            password_hash=hasher.hash(DEFAULT_PASSWORD),
            role="admin",
            created_at=datetime.now(UTC),
        )
    return str(user.id)


@pytest.fixture
def bootstrap_client(tmp_path: Path) -> Iterator[TestClient]:
    """An app in ``bootstrap`` mode: auth surfaces live, project APIs 503."""
    settings = documentation_auth_settings(tmp_path / ".sentinel")
    settings = settings.model_copy(update={"mode": "bootstrap"})
    # bootstrap must NOT carry the sentinel (activation happens later); the
    # documentation settings write one, so point elsewhere.
    (tmp_path / ".sentinel").unlink(missing_ok=True)
    store = AuthStore(tmp_path / "auth.sqlite")
    with duckdb_backend(tmp_path / "db") as backend:
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            auth=settings,
            auth_store=store,
        )
        yield TestClient(app, raise_server_exceptions=False)
    store.close()


def test_bootstrap_blocks_project_apis_read_and_write(
    bootstrap_client: TestClient,
) -> None:
    pid = str(uuid.uuid4())
    # Reads and writes alike are 503 in bootstrap (§4.0) — nothing may be
    # created unowned or edited while adoption runs.
    read = bootstrap_client.get(f"/api/v1/projects/{pid}/draft")
    write = bootstrap_client.put(
        f"/api/v1/projects/{pid}/draft?create_if_absent=true",
        json={"name": "x", "codename": "y"},
    )
    listing = bootstrap_client.get("/api/v1/projects")
    assert read.status_code == 503
    assert write.status_code == 503
    assert listing.status_code == 503
    # The auth surface still works.
    assert bootstrap_client.get("/api/v1/auth/me").status_code == 401


@pytest.fixture
def enforced_admin_client(tmp_path: Path) -> Iterator[TestClient]:
    """Enforced app, logged in as a TOTP-confirmed admin."""
    settings = documentation_auth_settings(tmp_path / ".sentinel")
    store = AuthStore(tmp_path / "auth.sqlite")
    _admin(store, "boss@x.it")
    with duckdb_backend(tmp_path / "db") as backend:
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            auth=settings,
            auth_store=store,
        )
        client = TestClient(app, raise_server_exceptions=False)
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "boss@x.it", "password": DEFAULT_PASSWORD},
        )
        assert login.status_code == 200 and login.json()["mfa_required"]
        enroll_and_verify_totp(client)
        yield client
    store.close()


def test_admin_can_invite_and_list_users(
    enforced_admin_client: TestClient,
) -> None:
    invite = enforced_admin_client.post(
        "/api/v1/admin/invites", json={"email": "newbie@x.it", "role": "member"}
    )
    assert invite.status_code == 201, invite.text
    assert "#token=" in invite.json()["invite_url"]

    users = enforced_admin_client.get("/api/v1/admin/users")
    assert users.status_code == 200
    page = users.json()
    assert any(u["email"] == "boss@x.it" for u in page["items"])
    # An administrator who signed in and enrolled reads as TOTP-confirmed: a
    # promoted account that has NOT enrolled cannot use any admin route, and
    # without this field the two look identical in the table.
    assert all(u["totp_confirmed"] for u in page["items"] if u["role"] == "admin")
    # One page held everything, so there is nothing to continue to.
    assert page["truncated"] is False


def test_last_active_admin_cannot_be_demoted_or_disabled(
    enforced_admin_client: TestClient,
) -> None:
    users = enforced_admin_client.get("/api/v1/admin/users").json()["items"]
    admin_id = next(u["id"] for u in users if u["email"] == "boss@x.it")

    demote = enforced_admin_client.patch(
        f"/api/v1/admin/users/{admin_id}", json={"role": "member"}
    )
    assert demote.status_code == 409
    disable = enforced_admin_client.patch(
        f"/api/v1/admin/users/{admin_id}", json={"status": "disabled"}
    )
    assert disable.status_code == 409


def test_system_mutations_require_the_catastrophic_mfa_window(
    enforced_admin_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An ordinary admin session stays readable after the tighter system window,
    but every deployment-wide mutation refuses before touching state."""

    future = datetime.now(UTC) + timedelta(minutes=11)
    monkeypatch.setattr("ghsci.api.auth_dependencies.utcnow", lambda: future)

    assert enforced_admin_client.get("/api/v1/admin/users").status_code == 200
    assert enforced_admin_client.get("/api/v1/system/storage").status_code == 200
    assert enforced_admin_client.delete("/api/v1/system/cache").status_code == 403
    assert enforced_admin_client.delete("/api/v1/system/scratch").status_code == 403
    assert (
        enforced_admin_client.delete("/api/v1/system/indicator-results").status_code
        == 403
    )
    reset = enforced_admin_client.post(
        "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
    )
    assert reset.status_code == 403
    assert reset.json()["code"] == "recent_mfa_required"


def test_recent_admin_can_complete_system_mutations(
    enforced_admin_client: TestClient,
) -> None:
    assert enforced_admin_client.delete("/api/v1/system/cache").status_code == 204
    assert enforced_admin_client.delete("/api/v1/system/scratch").status_code == 204
    assert (
        enforced_admin_client.delete("/api/v1/system/indicator-results").status_code
        == 204
    )
    assert (
        enforced_admin_client.post(
            "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
        ).status_code
        == 204
    )


def test_member_cannot_reach_admin_or_system(tmp_path: Path) -> None:
    """A logged-in member (no TOTP, no admin role) is refused the admin and
    system surfaces."""
    settings = documentation_auth_settings(tmp_path / ".sentinel")
    store = AuthStore(tmp_path / "auth.sqlite")
    hasher = PasswordService(max_concurrency=1)
    with store.repository() as repo:
        repo.create_user(
            user_id=AuthUserId(uuid.uuid4()),
            email="m@x.it",
            email_normalized="m@x.it",
            email_verified=True,
            display_name=None,
            password_hash=hasher.hash(DEFAULT_PASSWORD),
            role="member",
            created_at=datetime.now(UTC),
        )
    with duckdb_backend(tmp_path / "db") as backend:
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            auth=settings,
            auth_store=store,
        )
        client = TestClient(app, raise_server_exceptions=False)
        login = client.post(
            "/api/v1/auth/login", json={"email": "m@x.it", "password": DEFAULT_PASSWORD}
        )
        assert login.status_code == 200 and not login.json()["mfa_required"]
        assert client.get("/api/v1/admin/users").status_code == 403
        assert (
            client.post(
                "/api/v1/system/reset", json={"confirm": "DELETE EVERYTHING"}
            ).status_code
            == 403
        )
    store.close()


def test_unconfirmed_admin_has_no_admin_privileges(tmp_path: Path) -> None:
    """§4.9: an admin who has not confirmed TOTP is not yet an administrator —
    the pending_mfa session reaches only the MFA challenge, and even a
    hypothetical active session without confirmed TOTP is refused admin."""
    settings = documentation_auth_settings(tmp_path / ".sentinel")
    store = AuthStore(tmp_path / "auth.sqlite")
    _admin(store, "boss@x.it")
    with duckdb_backend(tmp_path / "db") as backend:
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            auth=settings,
            auth_store=store,
        )
        client = TestClient(app, raise_server_exceptions=False)
        client.post(
            "/api/v1/auth/login",
            json={"email": "boss@x.it", "password": DEFAULT_PASSWORD},
        )
        # pending_mfa: the admin surface is unreachable until TOTP is confirmed.
        assert client.get("/api/v1/admin/users").status_code == 401
    store.close()


def test_a_member_cannot_follow_or_resume_another_members_project_deletion(
    tmp_path: Path,
) -> None:
    """The deletion routes carry the session gate only; whose operation it is, is
    checked in the handler (``project_deletions._load``)."""
    settings = documentation_auth_settings(tmp_path / ".sentinel")
    store = AuthStore(tmp_path / "auth.sqlite")
    hasher = PasswordService(max_concurrency=1)
    with store.repository() as repo:
        for email in ("m1@x.it", "m2@x.it"):
            repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email=email,
                email_normalized=email,
                email_verified=True,
                display_name=None,
                password_hash=hasher.hash(DEFAULT_PASSWORD),
                role="member",
                created_at=datetime.now(UTC),
            )
    with duckdb_backend(tmp_path / "db") as backend:
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            auth=settings,
            auth_store=store,
        )
        owner, other = (
            TestClient(app, raise_server_exceptions=False) for _ in range(2)
        )
        for client, email in ((owner, "m1@x.it"), (other, "m2@x.it")):
            signed_in = client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": DEFAULT_PASSWORD},
            )
            assert signed_in.status_code == 200, signed_in.text
        project_id = uuid.uuid4()
        created = owner.put(
            f"/api/v1/projects/{project_id}/draft?create_if_absent=true",
            json={"name": "Gone", "codename": "gone"},
        )
        assert created.status_code == 200, created.text
        deleted = owner.delete(f"/api/v1/projects/{project_id}")
        assert deleted.status_code == 202, deleted.text
        operation = f"/api/v1/project-deletions/{deleted.json()['operation_id']}"

        assert owner.get(operation).status_code == 200
        for refused in (other.get(operation), other.post(f"{operation}/resume")):
            assert refused.status_code == 403, refused.text
            assert refused.json()["code"] == "deletion_not_yours"
    store.close()
