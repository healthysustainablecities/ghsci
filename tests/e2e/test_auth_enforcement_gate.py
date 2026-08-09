"""Tier 5 — the PR 6 deployment gate: enforcement actually stays on (§11).

One claim, and it is the one that says the whole feature works end to end:
**disable a user and their very next request is 401.** Everything else in the
system — sessions, cookies, the identity store, the route policy — can be
individually correct while this is false, and if it is false the deployment is
authenticating but not authorizing.

Also pinned here: the disabled user cannot get back in with the password they
still know, and the administrator who disabled them is unaffected (a revocation
that logged everyone out would be noticed; one that logged out only the wrong
person would not).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from tests._support.auth_http import (
    DEFAULT_PASSWORD,
    accept_invite,
    enroll_and_verify_totp,
)

pytestmark = pytest.mark.e2e


@pytest.fixture
def app_root(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def app(app_root: Path) -> FastAPI:
    return build_documentation_app(app_root)


@pytest.fixture
def admin(app: FastAPI) -> Iterator[TestClient]:
    yield TestClient(app)


@pytest.fixture
def member(app: FastAPI) -> Iterator[TestClient]:
    """A second client against the SAME app — two browsers, one deployment.

    ``TestClient`` carries its own cookie jar, so one app is enough; two apps
    over one data directory would be two deployments, which is not the claim.
    """

    yield TestClient(app)


def _sign_in_admin(
    client: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(app_root))
    assert bootstrap_main(["--email", "boss@x.it"]) == 0
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", capsys.readouterr().out)
    assert match
    accept_invite(client, match.group(1))
    enroll_and_verify_totp(client)


def _invite_member(admin: TestClient, member: TestClient) -> str:
    created = admin.post(
        "/api/v1/admin/invites", json={"email": "mem@x.it", "role": "member"}
    )
    assert created.status_code == 201, created.text
    token = created.json()["invite_url"].split("#token=")[1]
    accepted = accept_invite(member, token)
    return str(accepted["id"])


def test_disabling_a_user_401s_their_next_request(
    admin: TestClient,
    member: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _sign_in_admin(admin, app_root, capsys, monkeypatch)
    member_id = _invite_member(admin, member)

    # The member has a working session right now.
    assert member.get("/api/v1/auth/me").status_code == 200
    assert member.get("/api/v1/projects").status_code == 200

    disabled = admin.patch(
        f"/api/v1/admin/users/{member_id}", json={"status": "disabled"}
    )
    assert disabled.status_code == 200, disabled.text

    # THE GATE. No sweep, no restart, no waiting for a TTL.
    assert member.get("/api/v1/projects").status_code == 401
    assert member.get("/api/v1/auth/me").status_code == 401


def test_a_disabled_user_cannot_sign_back_in(
    admin: TestClient,
    member: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """They still know the password; that must stop being enough."""

    _sign_in_admin(admin, app_root, capsys, monkeypatch)
    member_id = _invite_member(admin, member)
    admin.patch(f"/api/v1/admin/users/{member_id}", json={"status": "disabled"})
    member.cookies.clear()

    attempt = member.post(
        "/api/v1/auth/login",
        json={"email": "mem@x.it", "password": DEFAULT_PASSWORD},
    )

    assert attempt.status_code == 401


def test_disabling_one_user_leaves_the_others_alone(
    admin: TestClient,
    member: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _sign_in_admin(admin, app_root, capsys, monkeypatch)
    member_id = _invite_member(admin, member)
    admin.patch(f"/api/v1/admin/users/{member_id}", json={"status": "disabled"})

    assert admin.get("/api/v1/auth/me").status_code == 200


def test_an_unknown_user_id_is_404_not_500(
    admin: TestClient,
    app_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _sign_in_admin(admin, app_root, capsys, monkeypatch)

    response = admin.patch(
        f"/api/v1/admin/users/{uuid.uuid4()}", json={"status": "disabled"}
    )

    assert response.status_code == 404
