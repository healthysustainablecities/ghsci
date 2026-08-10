"""Tier 5 — the paged user table, TOTP status, and the per-user project list.

These are the three things an administrator needs before deciding what to do
about an account, and each exists because its absence is silently misleading:

* an unpaginated table serializes the whole installation into one response;
* an administrator with no confirmed TOTP is refused by ``require_admin`` on
  every admin route, so without the flag that row looks like a working
  administrator and is not one;
* "close this account" and "close this account and its four projects" are
  different decisions, and the user table alone cannot tell them apart.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import UserDeletionOperation
from tests._support.auth_http import accept_invite, enroll_and_verify_totp

_USERS = "/api/v1/admin/users"
_INVITES = "/api/v1/admin/invites"


@pytest.fixture
def admin_client(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setenv("GHSCI_STORAGE__DATA_DIR", str(tmp_path))
    client = TestClient(build_documentation_app(tmp_path))
    assert bootstrap_main(["--email", "admin@example.org"]) == 0
    match = re.search(r"#token=([A-Za-z0-9_\-]+)", capsys.readouterr().out)
    assert match
    accept_invite(client, match.group(1))
    _, recovery_codes = enroll_and_verify_totp(client)
    # Stashed rather than threaded through every test as a tuple: only the
    # re-verification test needs them.
    client.recovery_codes = recovery_codes  # type: ignore[attr-defined]
    yield client


def _add_member(admin_client: TestClient, email: str) -> None:
    """Invite and accept, so a real ACCOUNT exists. On its own client: accepting
    sets a session cookie, and doing it on the administrator's client would sign
    the administrator out halfway through the test."""

    created = admin_client.post(_INVITES, json={"email": email})
    assert created.status_code == 201, created.text
    token = created.json()["invite_url"].split("#token=", 1)[1]
    invitee = TestClient(admin_client.app)
    accept_invite(invitee, token)


@pytest.mark.e2e
def test_the_user_table_pages_with_a_keyset_cursor(admin_client: TestClient) -> None:
    """Every row exactly once across the pages, and no row twice.

    The point of a keyset cursor rather than an offset: accounts are created
    and deleted while the table is being read, and an offset skips or repeats
    exactly then.
    """

    for name in ("ada", "grace", "alan"):
        _add_member(admin_client, f"{name}@example.org")

    first = admin_client.get(_USERS, params={"limit": 1}).json()
    assert len(first["items"]) == 1
    assert first["next_cursor"]

    seen = [row["email"] for row in first["items"]]
    cursor = first["next_cursor"]
    while cursor:
        page = admin_client.get(_USERS, params={"limit": 1, "cursor": cursor}).json()
        seen.extend(row["email"] for row in page["items"])
        cursor = page["next_cursor"]

    assert sorted(seen) == [
        "ada@example.org",
        "admin@example.org",
        "alan@example.org",
        "grace@example.org",
    ]
    assert len(seen) == len(set(seen)), "a row appeared on two pages"


@pytest.mark.e2e
def test_the_page_size_is_capped(admin_client: TestClient) -> None:
    """A cursor endpoint with no ceiling is a way to ask the server to
    serialize the whole table in one response. 400, not 422 — the app maps
    validation failures to RFC 9457 problem documents."""

    refused = admin_client.get(_USERS, params={"limit": 5_000})
    assert refused.status_code == 400, refused.text


@pytest.mark.e2e
def test_totp_status_is_reported(admin_client: TestClient) -> None:
    page = admin_client.get(_USERS).json()
    admin = next(row for row in page["items"] if row["email"] == "admin@example.org")
    assert admin["totp_confirmed"] is True


@pytest.mark.e2e
def test_a_user_with_no_projects_says_so(admin_client: TestClient) -> None:
    """The empty answer is the useful one: it says deleting this account
    destroys no project data."""

    page = admin_client.get(_USERS).json()
    admin_id = next(
        row["id"] for row in page["items"] if row["email"] == "admin@example.org"
    )

    owned = admin_client.get(f"{_USERS}/{admin_id}/projects")
    assert owned.status_code == 200
    assert owned.json() == []


@pytest.mark.e2e
def test_projects_for_an_unknown_user_is_404(admin_client: TestClient) -> None:
    unknown = "11111111-1111-4111-8111-111111111111"
    response = admin_client.get(f"{_USERS}/{unknown}/projects")
    assert response.status_code == 404
    assert response.json()["code"] == "user_not_found"


@pytest.mark.e2e
def test_invitations_page_the_same_way(admin_client: TestClient) -> None:
    """Reissuing is revoke-and-create, so one address accumulates a row per
    attempt — this table outgrows the user table it describes."""

    for name in ("ada", "grace", "alan"):
        admin_client.post(_INVITES, json={"email": f"{name}@example.org"})

    first = admin_client.get(_INVITES, params={"limit": 2}).json()
    assert len(first["items"]) == 2
    assert first["next_cursor"]

    seen = {row["email"] for row in first["items"]}
    rest = admin_client.get(
        _INVITES, params={"limit": 50, "cursor": first["next_cursor"]}
    ).json()
    seen |= {row["email"] for row in rest["items"]}

    # Three invited plus the bootstrap admin's own accepted invite.
    assert seen == {
        "ada@example.org",
        "grace@example.org",
        "alan@example.org",
        "admin@example.org",
    }
    assert rest["next_cursor"] is None


@pytest.mark.e2e
def test_an_active_session_can_refresh_its_recent_mfa_window(
    admin_client: TestClient,
) -> None:
    """The way back from `recent_mfa_required`, without signing out.

    `POST /auth/totp/verify` accepts an ACTIVE session precisely so it can
    refresh the stamp — `current_identity_pending` says so in as many words,
    and the route branches on `state == "pending_mfa"` to `record_mfa_verified`
    rather than establishing a new session. The admin console's re-verify
    prompt is built on that, so if this route ever stopped accepting an active
    session the only remedy on offer would silently go back to
    sign-out-and-sign-in-again.

    A RECOVERY code, not a TOTP one, and not for variety: the fixture just
    verified with the current time step, and the replay guard claims that step
    (and N-1 with it), so the same code cannot verify twice. That is the guard
    working. A recovery code is single-use and unaffected — and it is the other
    branch the prompt offers.
    """

    before = admin_client.get("/api/v1/auth/me").json()
    assert before["role"] == "admin"

    # Recent MFA is still live from the fixture's enrollment, so a sensitive
    # mutation works before we touch anything.
    assert (
        admin_client.post(_INVITES, json={"email": "before@example.org"}).status_code
        == 201
    )

    refreshed = admin_client.post(
        "/api/v1/auth/totp/verify",
        json={"recovery_code": admin_client.recovery_codes[0]},  # type: ignore[attr-defined]
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["mfa_required"] is False

    # Still the same session, still signed in, and still able to act.
    assert admin_client.get("/api/v1/auth/me").json()["id"] == before["id"]
    assert (
        admin_client.post(_INVITES, json={"email": "after@example.org"}).status_code
        == 201
    )


@pytest.mark.e2e
def test_a_failed_deletion_refuses_reactivation_and_reinvite(
    admin_client: TestClient,
) -> None:
    """A terminal worker failure freezes credentials until that SAME operation
    is explicitly resumed; it must not reopen normal account administration."""

    email = "deleting@example.org"
    _add_member(admin_client, email)
    users = admin_client.get(_USERS).json()["items"]
    user_id = next(row["id"] for row in users if row["email"] == email)
    now = datetime.now(UTC)
    operation_id = str(uuid.uuid4())
    store = admin_client.app.state.auth_runtime.store
    with store.repository() as repo:
        repo.freeze_user_for_deletion(
            UserDeletionOperation(
                id=operation_id,
                target_user_id=AuthUserId(user_id),
                target_email_hint=email,
                created_at=now,
                updated_at=now,
            ),
            [],
            at=now,
        )
        repo.record_user_deletion_failure(
            operation_id,
            category="terminal",
            message="manual repair required",
            next_attempt_at=None,
            at=now,
        )

    enabled = admin_client.patch(f"{_USERS}/{user_id}", json={"status": "active"})
    assert enabled.status_code == 409
    assert enabled.json()["code"] == "account_deletion_in_progress"

    reinvited = admin_client.post(_INVITES, json={"email": email})
    assert reinvited.status_code == 409
    assert reinvited.json()["code"] == "account_deletion_in_progress"
