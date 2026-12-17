"""Tier 5 — approving a list of emails in one request (§4.5).

An approval is an ordinary member invitation created with no mail: the
colleague signs in with Google or GitHub under that address and the callback
redeems it by verified email. These tests pin the per-address outcomes.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.api.app import create_app
from ghsci.api.docs_app import documentation_auth_settings
from ghsci.auth.passwords import PasswordService, hash_token, new_token
from ghsci.storage.ids import AuthInviteId, AuthUserId, new_row_id
from ghsci.storage.interfaces.identity import InvitePurpose, UserRole
from ghsci.storage.sqlite.auth_store import AuthStore
from tests._support.auth_http import DEFAULT_PASSWORD, enroll_and_verify_totp
from tests._support.duckdb_backend import duckdb_backend
from tests._support.workflow_plane import make_control_plane

pytestmark = pytest.mark.e2e

_APPROVALS = "/api/v1/admin/invites/approvals"
_INVITES = "/api/v1/admin/invites"


class Admin:
    def __init__(self, client: TestClient, store: AuthStore) -> None:
        self.client = client
        self.store = store

    def approve(self, emails: list[str], **body: Any) -> Any:
        return self.client.post(_APPROVALS, json={"emails": emails, **body})

    def outcomes(self, emails: list[str], **body: Any) -> list[tuple[str, str]]:
        response = self.approve(emails, **body)
        assert response.status_code == 200, response.text
        return [(i["email"], i["outcome"]) for i in response.json()["items"]]

    def invites(self, email: str) -> list[dict[str, Any]]:
        items = self.client.get(_INVITES, params={"limit": 100}).json()["items"]
        return [i for i in items if i["email"] == email]

    def seed_invite(
        self,
        email: str,
        *,
        role: UserRole = "member",
        purpose: InvitePurpose = "invite",
        expired: bool = False,
    ) -> AuthInviteId:
        now = datetime.now(UTC)
        created = now - timedelta(days=10) if expired else now
        with self.store.repository() as repo:
            invite = repo.create_invite(
                invite_id=AuthInviteId(new_row_id()),
                email_normalized=email,
                token_hash=hash_token(new_token()),
                role=role,
                purpose=purpose,
                invited_by=None,
                created_at=created,
                expires_at=created + timedelta(days=7),
            )
        return invite.id


@pytest.fixture
def make_admin(tmp_path: Path) -> Iterator[Callable[..., Admin]]:
    """An enforced app signed in as a TOTP-confirmed admin, built like
    ``test_admin_and_modes.enforced_admin_client``; ``settings`` overrides
    the deployment's auth settings."""

    stack: list[Any] = []

    def build(**settings: Any) -> Admin:
        auth = documentation_auth_settings(tmp_path / ".sentinel").model_copy(
            update=settings
        )
        store = AuthStore(tmp_path / "auth.sqlite")
        with store.repository() as repo:
            repo.create_user(
                user_id=AuthUserId(uuid.uuid4()),
                email="boss@x.it",
                email_normalized="boss@x.it",
                email_verified=True,
                display_name=None,
                password_hash=PasswordService(max_concurrency=1).hash(DEFAULT_PASSWORD),
                role="admin",
                created_at=datetime.now(UTC),
            )
        backend_cm = duckdb_backend(tmp_path / "db")
        backend = backend_cm.__enter__()
        stack.append((backend_cm, store))
        app = create_app(
            backend,
            control_plane=make_control_plane(tmp_path),
            auth=auth,
            auth_store=store,
        )
        client = TestClient(app, raise_server_exceptions=False)
        login = client.post(
            "/api/v1/auth/login",
            json={"email": "boss@x.it", "password": DEFAULT_PASSWORD},
        )
        assert login.status_code == 200 and login.json()["mfa_required"]
        enroll_and_verify_totp(client)
        return Admin(client, store)

    yield build
    for backend_cm, store in stack:
        backend_cm.__exit__(None, None, None)
        store.close()


@pytest.fixture
def admin(make_admin: Callable[..., Admin]) -> Admin:
    return make_admin()


def test_approves_new_addresses_as_members_without_mail(admin: Admin) -> None:
    response = admin.approve(["ada@x.it", "grace@x.it"])

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    items = response.json()["items"]
    assert [(i["email"], i["outcome"]) for i in items] == [
        ("ada@x.it", "approved"),
        ("grace@x.it", "approved"),
    ]
    in_30_days = datetime.now(UTC) + timedelta(days=30)
    for item in items:
        expires = datetime.fromisoformat(item["expires_at"])
        assert abs(expires - in_30_days) < timedelta(minutes=1)
        (row,) = admin.invites(item["email"])
        assert row["role"] == "member"
        assert row["purpose"] == "invite"
        # Nothing was handed to delivery: no attempt recorded for the token.
        assert row["delivery_last_attempt_at"] is None


def test_normalises_and_deduplicates(admin: Admin) -> None:
    assert admin.outcomes(["A@x.it", "a@x.it ", "b@x.it"]) == [
        ("a@x.it", "approved"),
        ("b@x.it", "approved"),
    ]


def test_invalid_line_does_not_fail_the_batch(admin: Admin) -> None:
    response = admin.approve(["ok@x.it", "nope"])

    assert response.status_code == 200, response.text
    assert [
        (i["email"], i["outcome"], i["expires_at"] is None)
        for i in response.json()["items"]
    ] == [("ok@x.it", "approved", False), ("nope", "invalid", True)]


def test_existing_member_reported(admin: Admin) -> None:
    assert admin.outcomes(["Boss@x.it"]) == [("boss@x.it", "already_member")]
    assert admin.invites("boss@x.it") == []


def test_live_member_invitation_untouched(admin: Admin) -> None:
    created = admin.client.post(_INVITES, json={"email": "ada@x.it"})
    assert created.status_code == 201
    token = re.search(r"#token=([A-Za-z0-9_\-]+)", created.json()["invite_url"])
    assert token
    (before,) = admin.invites("ada@x.it")

    response = admin.approve(["ada@x.it"])

    (item,) = response.json()["items"]
    assert item["outcome"] == "already_approved"
    assert datetime.fromisoformat(item["expires_at"]) == datetime.fromisoformat(
        before["expires_at"]
    )
    assert admin.invites("ada@x.it") == [before]
    probe = admin.client.post(
        "/api/v1/auth/invites/probe", json={"token": token.group(1)}
    )
    assert probe.status_code == 200


@pytest.mark.parametrize(
    ("role", "purpose"), [("admin", "invite"), ("member", "account_recovery")]
)
def test_admin_or_recovery_invitation_reported_as_conflicting(
    admin: Admin, role: UserRole, purpose: InvitePurpose
) -> None:
    admin.seed_invite("ada@x.it", role=role, purpose=purpose)
    (before,) = admin.invites("ada@x.it")

    assert admin.outcomes(["ada@x.it"]) == [("ada@x.it", "conflicting_invitation")]
    assert admin.invites("ada@x.it") == [before]


def test_expired_pending_row_is_replaced(admin: Admin) -> None:
    old_id = admin.seed_invite("ada@x.it", expired=True)

    assert admin.outcomes(["ada@x.it"]) == [("ada@x.it", "approved")]
    rows = {row["id"]: row for row in admin.invites("ada@x.it")}
    assert rows[str(old_id)]["revoked_at"] is not None
    (new,) = [row for row in rows.values() if row["id"] != str(old_id)]
    assert new["revoked_at"] is None and new["role"] == "member"


def test_domain_filter_applies(make_admin: Callable[..., Admin]) -> None:
    admin = make_admin(allowed_email_domains=["x.it"])
    assert admin.outcomes(["ok@x.it", "no@y.it"]) == [
        ("ok@x.it", "approved"),
        ("no@y.it", "domain_not_allowed"),
    ]
    assert admin.invites("no@y.it") == []


def test_lifetime_beyond_max_is_rejected(make_admin: Callable[..., Admin]) -> None:
    admin = make_admin(invite_max_lifetime_s=7 * 24 * 3600)
    assert admin.approve(["ada@x.it"], expires_in_days=31).status_code == 400
    too_long = admin.approve(["ada@x.it"], expires_in_days=10)
    assert too_long.status_code == 400
    assert too_long.json()["code"] == "approval_lifetime_too_long"
    assert admin.invites("ada@x.it") == []
    assert admin.outcomes(["ada@x.it"], expires_in_days=7) == [("ada@x.it", "approved")]


def test_more_than_100_addresses_rejected(admin: Admin) -> None:
    emails = [f"u{n}@x.it" for n in range(101)]
    assert admin.approve(emails).status_code == 400
    assert admin.approve([]).status_code == 400


def test_rate_limit_stops_mid_batch(make_admin: Callable[..., Admin]) -> None:
    admin = make_admin(invite_mint_max_per_hour=2)
    response = admin.approve(["a@x.it", "b@x.it", "c@x.it", "bad line"])
    assert [(i["email"], i["outcome"]) for i in response.json()["items"]] == [
        ("a@x.it", "approved"),
        ("b@x.it", "approved"),
        ("c@x.it", "rate_limited"),
        ("bad line", "rate_limited"),
    ]
    assert admin.invites("c@x.it") == []


def test_pending_access_request_is_closed(admin: Admin) -> None:
    asked = admin.client.post(
        "/api/v1/auth/access-requests", json={"email": "Ada@x.it"}
    )
    assert asked.status_code == 202

    assert admin.outcomes(["ada@x.it"]) == [("ada@x.it", "approved")]

    (row,) = admin.client.get(
        "/api/v1/admin/access-requests", params={"status": "invited"}
    ).json()["items"]
    (invite,) = admin.invites("ada@x.it")
    assert row["email"] == "ada@x.it"
    assert row["invite_id"] == invite["id"]


def test_requires_recent_mfa(admin: Admin, monkeypatch: pytest.MonkeyPatch) -> None:
    later = datetime.now(UTC) + timedelta(hours=2)
    monkeypatch.setattr("ghsci.api.auth_dependencies.utcnow", lambda: later)

    single = admin.client.post(_INVITES, json={"email": "ada@x.it"})
    bulk = admin.approve(["ada@x.it"])

    assert bulk.status_code == single.status_code == 403
    assert bulk.json()["type"] == single.json()["type"]
    assert bulk.json()["code"] == "recent_mfa_required"


def test_audits_each_created_row_and_the_tally(
    admin: Admin, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO", logger="ghsci.auth.audit"):
        admin.outcomes(["ada@x.it", "nope", "boss@x.it"])

    records = [r.audit for r in caplog.records if hasattr(r, "audit")]
    (created,) = [r for r in records if r["event"] == "admin.invite.create"]
    assert created["target_email"] == "ada@x.it"
    assert created["via"] == "approval"
    (bulk,) = [r for r in records if r["event"] == "admin.invite.approve_bulk"]
    assert bulk["outcomes"] == {"approved": 1, "invalid": 1, "already_member": 1}
