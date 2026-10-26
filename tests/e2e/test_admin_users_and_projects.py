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
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.bootstrap import main as bootstrap_main
from ghsci.settings.examples import BUILTIN_EXAMPLE_CODENAMES
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import UserDeletionOperation
from tests._support.auth_http import (
    DEFAULT_PASSWORD,
    accept_invite,
    enroll_and_verify_totp,
)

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


def _find(admin_client: TestClient, email: str) -> dict:
    """One row from the table, by address. The list is unpaged, so this sees
    every account rather than whichever page happened to be fetched."""

    page = admin_client.get(_USERS).json()
    return next(row for row in page["items"] if row["email"] == email)


@pytest.mark.e2e
def test_the_user_table_arrives_in_one_response(admin_client: TestClient) -> None:
    """Every account, once, with no paging.

    This list used to be keyset-paged like the invitation and access-request
    queues. It is not one: those are worked through *while* being read, which is
    what an offset skips or repeats over. This table is searched and sorted in
    the browser, on columns — project counts, storage bytes — that live in other
    database files and cannot be reached by any ORDER BY over auth.sqlite. So it
    ships whole, and the cursor helpers stay where they are for the two lists
    that still need them.
    """

    for name in ("ada", "grace", "alan"):
        _add_member(admin_client, f"{name}@example.org")

    page = admin_client.get(_USERS).json()
    seen = [row["email"] for row in page["items"]]

    assert sorted(seen) == [
        "ada@example.org",
        "admin@example.org",
        "alan@example.org",
        "grace@example.org",
    ]
    assert len(seen) == len(set(seen)), "a row appeared twice"
    assert page["truncated"] is False
    # Deprecated, permanently null: a cached old bundle gates "Load more" on
    # its truthiness, and removing it would make that button append duplicates.
    assert page["next_cursor"] is None


@pytest.mark.e2e
def test_the_summary_counts_every_account_and_the_buckets_close(
    admin_client: TestClient,
) -> None:
    """The summary is global, and each account lands in exactly one bucket.

    An administrator has to be able to see that the numbers close; the two
    alerts this summary drives — administrators without TOTP, and stuck
    deletions — are worthless if some accounts are in no bucket at all.
    """

    for name in ("ada", "grace"):
        _add_member(admin_client, f"{name}@example.org")

    body = admin_client.get(_USERS).json()
    summary = body["summary"]

    assert summary["total"] == len(body["items"]) == 3
    assert (
        summary["total"]
        == summary["active"]
        + summary["disabled"]
        + summary["deleting"]
        + summary["deletion_failed"]
    )
    assert summary["admins"] == 1
    assert summary["admins_without_totp"] == 0


@pytest.mark.e2e
def test_a_disabled_account_moves_between_summary_buckets(
    admin_client: TestClient,
) -> None:
    _add_member(admin_client, "ada@example.org")
    ada = _find(admin_client, "ada@example.org")

    before = admin_client.get(_USERS).json()["summary"]
    patched = admin_client.patch(f"{_USERS}/{ada['id']}", json={"status": "disabled"})
    assert patched.status_code == 200, patched.text
    after = admin_client.get(_USERS).json()["summary"]

    assert after["active"] == before["active"] - 1
    assert after["disabled"] == before["disabled"] + 1
    assert after["total"] == before["total"]


@pytest.mark.e2e
def test_patch_returns_the_full_user_shape(admin_client: TestClient) -> None:
    """The one PATCH assertion on a 2xx body.

    `_user_out` builds a `UserOut` from an `AuthUser` alone, so any field added
    to the model without a default — or without a source on that path — turns
    every successful role and status change into a 500. Nothing else in the
    suite would catch it: the other PATCH tests assert 409s or discard the body.
    """

    _add_member(admin_client, "ada@example.org")
    ada = _find(admin_client, "ada@example.org")

    promoted = admin_client.patch(f"{_USERS}/{ada['id']}", json={"role": "admin"})
    assert promoted.status_code == 200, promoted.text
    body = promoted.json()

    assert body["role"] == "admin"
    assert body["email_verified"] is True
    assert body["deletion_stage"] is None
    # Identity, not usage: PATCH has no usage read behind it, and reporting a
    # confident zero would be a lie about what the account holds.
    assert body["usage"] == {
        "projects_owned": None,
        "workflow_runs": None,
        "last_run_at": None,
        "storage_bytes": None,
        "storage_measured_at": None,
    }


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
    # Every account is created holding its own copy of the built-in example, so
    # the empty state is reached by deleting it — which the delete guard allows
    # precisely because it keys on ownership and this copy is owned.
    assert sorted(p["codename"] for p in owned.json()) == sorted(
        BUILTIN_EXAMPLE_CODENAMES
    )
    for project in owned.json():
        deleted = admin_client.delete(f"/api/v1/projects/{project['id']}")
        assert deleted.status_code == 202, deleted.text

    assert admin_client.get(f"{_USERS}/{admin_id}/projects").json() == []


@pytest.mark.e2e
def test_project_counts_come_from_the_authoritative_tier(
    admin_client: TestClient,
) -> None:
    """Counted from DuckDB, not the lazy control-plane mirror.

    A project that never ran a workflow has no mirror row, so counting there
    would tell an administrator an account is empty when it is not — the same
    reason the per-user project list reads DuckDB.
    """

    _add_member(admin_client, "ada@example.org")
    ada = _find(admin_client, "ada@example.org")
    backend = admin_client.app.state.backend
    for codename in ("las-palmas", "valencia"):
        backend.project_config.save_draft(
            str(uuid.uuid4()),
            name=codename.title(),
            codename=codename,
            config={},
            create_if_absent=True,
            owner_id=ada["id"],
        )

    body = admin_client.get(_USERS).json()
    assert body["projects_partial"] is False
    examples = len(BUILTIN_EXAMPLE_CODENAMES)
    assert (
        _find(admin_client, "ada@example.org")["usage"]["projects_owned"]
        == 2 + examples
    )
    assert (
        next(row for row in body["items"] if row["email"] == "admin@example.org")[
            "usage"
        ]["projects_owned"]
        == examples
    ), "measured, not unmeasured: the admin owns only its built-in example copy"
    assert body["summary"]["projects_owned"] == 2 + 2 * examples


@pytest.mark.e2e
def test_an_unowned_project_is_reconciled_not_dropped(
    admin_client: TestClient,
) -> None:
    """``owner_id IS NULL`` is reachable — ``adopt_unowned_projects`` exists to
    fix it — so per-account counts cannot sum to the project total on their own.

    Without this number an administrator cross-checking against the project list
    sees a smaller figure, no explanation, and no way to find the difference.
    """

    backend = admin_client.app.state.backend
    backend.project_config.save_draft(
        str(uuid.uuid4()),
        name="Orphan",
        codename="orphan",
        config={},
        create_if_absent=True,
        owner_id=None,
    )

    summary = admin_client.get(_USERS).json()["summary"]
    # The admin's own copy of the built-in example — owned, and counted as such.
    assert summary["projects_owned"] == len(BUILTIN_EXAMPLE_CODENAMES)
    assert summary["projects_unattributed"] == 1


@pytest.mark.e2e
def test_the_export_is_a_csv_of_the_rows_that_were_asked_for(
    admin_client: TestClient,
) -> None:
    """Ids in, rows out, in the order asked for.

    The client sends what it is showing rather than a filter, because search and
    sorting run in the browser: re-deriving them here would be a second
    implementation of the same predicates, free to drift from the first.
    """

    for name in ("ada", "grace"):
        _add_member(admin_client, f"{name}@example.org")
    ada = _find(admin_client, "ada@example.org")
    grace = _find(admin_client, "grace@example.org")

    exported = admin_client.post(
        f"{_USERS}/export", json={"user_ids": [grace["id"], ada["id"]]}
    )
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    assert "ghsci-users-" in exported.headers["content-disposition"]
    assert exported.headers["cache-control"] == "no-store"

    text = exported.text
    # Without the BOM, Excel on Windows mangles every non-ASCII display name.
    assert text.startswith("﻿")
    rows = [line.split(",") for line in text.splitlines()]
    assert rows[0][1] == "email"
    assert [row[1] for row in rows[1:]] == ["grace@example.org", "ada@example.org"]


@pytest.mark.e2e
def test_the_export_never_carries_a_password_hash(admin_client: TestClient) -> None:
    """`AuthUser` carries the Argon2 hash and is read to build every row. The
    CSV is a second serialization path, governed by neither `UserOut`'s field
    list nor its `extra="forbid"` — so it gets its own assertion."""

    admin = _find(admin_client, "admin@example.org")
    exported = admin_client.post(f"{_USERS}/export", json={"user_ids": [admin["id"]]})
    assert exported.status_code == 200, exported.text
    assert "password_hash" not in exported.text
    assert "$argon2" not in exported.text


@pytest.mark.e2e
def test_the_export_skips_an_unknown_id(admin_client: TestClient) -> None:
    """The list a browser holds can go stale between load and export, and a 404
    for a just-deleted account is a worse outcome than one fewer row."""

    admin = _find(admin_client, "admin@example.org")
    unknown = "11111111-1111-4111-8111-111111111111"

    exported = admin_client.post(
        f"{_USERS}/export", json={"user_ids": [unknown, admin["id"], admin["id"]]}
    )
    assert exported.status_code == 200, exported.text
    body = [line for line in exported.text.splitlines() if "@example.org" in line]
    assert len(body) == 1


@pytest.mark.e2e
def test_the_user_list_never_carries_a_password_hash(
    admin_client: TestClient,
) -> None:
    """The fence that matters most. `AuthUser` carries the Argon2 hash and is
    read to build every row; only `UserOut` may leave the assembly."""

    raw = admin_client.get(_USERS).text
    assert "password_hash" not in raw
    assert "$argon2" not in raw


@pytest.mark.e2e
def test_the_detail_page_agrees_with_the_row_it_came_from(
    admin_client: TestClient,
) -> None:
    """Same assembly, so the two views cannot disagree.

    The cheaper-looking per-user project scan bypasses the DB gate, and a detail
    page reporting a different number from the row an administrator clicked is
    worse than one that degrades in the same way the list does.
    """

    _add_member(admin_client, "ada@example.org")
    ada = _find(admin_client, "ada@example.org")
    backend = admin_client.app.state.backend
    backend.project_config.save_draft(
        str(uuid.uuid4()),
        name="Las Palmas",
        codename="las-palmas",
        config={},
        create_if_absent=True,
        owner_id=ada["id"],
    )

    row = _find(admin_client, "ada@example.org")
    detail = admin_client.get(f"{_USERS}/{ada['id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()

    assert body["user"] == row
    assert body["user"]["usage"]["projects_owned"] == 1 + len(BUILTIN_EXAMPLE_CODENAMES)
    assert body["projects_partial"] is False
    # Password-only until an OAuth account is linked — this is the answer to
    # "how do I actually lock this person out".
    assert body["oauth_providers"] == []


@pytest.mark.e2e
def test_the_detail_page_never_carries_a_password_hash(
    admin_client: TestClient,
) -> None:
    admin = _find(admin_client, "admin@example.org")
    body = admin_client.get(f"{_USERS}/{admin['id']}").text
    assert "password_hash" not in body
    assert "$argon2" not in body


@pytest.mark.e2e
def test_the_detail_page_for_an_unknown_user_is_404(admin_client: TestClient) -> None:
    unknown = "11111111-1111-4111-8111-111111111111"
    response = admin_client.get(f"{_USERS}/{unknown}")
    assert response.status_code == 404
    assert response.json()["code"] == "user_not_found"


@pytest.mark.e2e
def test_storage_is_unmeasured_until_a_sweep_runs(admin_client: TestClient) -> None:
    """Null, not zero. An account nobody has measured may well hold gigabytes,
    and reporting 0 B would be a confident wrong answer rather than an absent
    one — which is why the column renders an em dash and sorts last."""

    row = _find(admin_client, "admin@example.org")
    assert row["usage"]["storage_bytes"] is None
    assert row["usage"]["storage_measured_at"] is None

    summary = admin_client.get(_USERS).json()["summary"]
    assert summary["storage_bytes"] is None
    assert summary["storage_measured_at"] is None


@pytest.mark.e2e
def test_storage_measurement_says_so_when_there_is_no_deployment(
    admin_client: TestClient,
) -> None:
    """This file's app is built by the documentation factory, which wires no
    deployment — so there is nothing to measure and the route says that rather
    than failing obscurely. The working path is exercised against a real
    deployment in tests/e2e/test_admin_storage_usage.py.

    It also proves the route is reachable at all: two path segments after
    `/users`, so `GET /users/{user_id}` cannot capture it.
    """

    status = admin_client.get(f"{_USERS}/usage/refresh")
    assert status.status_code == 503
    assert status.json()["code"] == "usage_refresh_unavailable"


@pytest.mark.e2e
def test_a_member_cannot_start_a_sweep(admin_client: TestClient) -> None:
    """It is the one endpoint that lets a session pin the box's I/O for
    minutes."""

    _add_member(admin_client, "ada@example.org")
    member = TestClient(admin_client.app)
    signed_in = member.post(
        "/api/v1/auth/login",
        json={"email": "ada@example.org", "password": DEFAULT_PASSWORD},
    )
    assert signed_in.status_code in (200, 202), signed_in.text

    refused = member.post(f"{_USERS}/usage/refresh")
    assert refused.status_code in (401, 403)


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

    # The console must show this as FAILED, not as a deletion in progress: the
    # account is frozen, its data is undeleted, and only an administrator
    # resuming that same operation clears it. The repository's own
    # `is_user_deleting` cannot make this distinction — it tests
    # `stage <> 'done'`, the fail-closed freeze predicate, which counts a stuck
    # deletion as one still running.
    row = _find(admin_client, email)
    assert row["deletion_stage"] == "failed"
    summary = admin_client.get(_USERS).json()["summary"]
    assert summary["deletion_failed"] == 1
    assert summary["deleting"] == 0

    enabled = admin_client.patch(f"{_USERS}/{user_id}", json={"status": "active"})
    assert enabled.status_code == 409
    assert enabled.json()["code"] == "account_deletion_in_progress"

    reinvited = admin_client.post(_INVITES, json={"email": email})
    assert reinvited.status_code == 409
    assert reinvited.json()["code"] == "account_deletion_in_progress"


@pytest.mark.e2e
def test_resend_rotates_the_link_rather_than_replacing_the_invitation(
    admin_client: TestClient,
) -> None:
    """The raw token is unrecoverable — only its SHA-256 is stored — so
    resending the SAME link is impossible by construction. Rotation in place is
    what keeps the row identity that `auth_access_request.invite_id` points at
    and the `created_at` the keyset cursor depends on."""

    created = admin_client.post(_INVITES, json={"email": "ada@example.org"})
    assert created.status_code == 201
    invite_id = created.json()["id"]
    first_url = created.json()["invite_url"]

    resent = admin_client.post(f"{_INVITES}/{invite_id}/resend")

    assert resent.status_code == 200
    body = resent.json()
    assert body["id"] == invite_id, "the same invitation, not a replacement"
    assert body["invite_url"] != first_url
    # The old link is dead, and its page says nothing about why — one shape for
    # expired, revoked and unknown, so there is no oracle.
    stale = re.search(r"#token=([A-Za-z0-9_\-]+)", first_url)
    assert stale
    probe = admin_client.post(
        "/api/v1/auth/invites/probe", json={"token": stale.group(1)}
    )
    assert probe.status_code == 404
    # One row still, and the resend's own state is visible in the table.
    rows = [
        row
        for row in admin_client.get(_INVITES).json()["items"]
        if row["email"] == "ada@example.org"
    ]
    assert len(rows) == 1
    # `manual` is the default mode: nothing was sent, and the row says so
    # rather than claiming a delivery that never happened.
    assert rows[0]["delivery_state"] == "manual"
    assert rows[0]["delivery_error"] is None


@pytest.mark.e2e
def test_resend_refuses_an_invitation_that_is_no_longer_live(
    admin_client: TestClient,
) -> None:
    """Each refusal carries a machine-readable `state`, because the console
    branches on it — a revoked row offers Invite again, not Resend — and a
    static problem detail would collapse them into one sentence."""

    created = admin_client.post(_INVITES, json={"email": "grace@example.org"})
    invite_id = created.json()["id"]
    assert admin_client.delete(f"{_INVITES}/{invite_id}").status_code == 204

    refused = admin_client.post(f"{_INVITES}/{invite_id}/resend")

    assert refused.status_code == 409
    problem = refused.json()
    assert problem["code"] == "invite_not_live"
    assert problem["context"]["state"] == "revoked"
    assert "revoked" in problem["detail"], "not one sentence for four states"

    unknown = "11111111-1111-4111-8111-111111111111"
    missing = admin_client.post(f"{_INVITES}/{unknown}/resend")
    assert missing.status_code == 404
    assert missing.json()["code"] == "invite_not_found"


@pytest.mark.e2e
def test_minting_invitations_is_rate_limited_per_address(
    admin_client: TestClient,
) -> None:
    """`require_recent_admin` bounds WHO can invite, not how often.

    Charged from every minting route and keyed on the address, so a
    revoke/create/resend loop cannot reset it — and it must surface as a 429
    with `Retry-After`, not the unhandled 500 an admin route would otherwise
    give: nothing under `routes/admin/` maps `RateLimitedError`.
    """

    created = admin_client.post(_INVITES, json={"email": "alan@example.org"})
    invite_id = created.json()["id"]

    # One create plus five resends is six charges against a limit of five.
    codes = [
        admin_client.post(f"{_INVITES}/{invite_id}/resend").status_code
        for _ in range(5)
    ]

    assert codes[:4] == [200, 200, 200, 200]
    assert codes[4] == 429
    limited = admin_client.post(f"{_INVITES}/{invite_id}/resend")
    assert limited.status_code == 429
    assert limited.headers["Retry-After"]
    # A different address is unaffected: the key is the address, not the actor.
    assert admin_client.post(
        _INVITES, json={"email": "ada@example.org"}
    ).status_code == (201)


@pytest.mark.e2e
def test_an_invitation_past_the_lifetime_cap_is_re_decided_not_extended(
    admin_client: TestClient,
) -> None:
    """Without a cap, resending keeps an invitation alive forever and the sweep
    never collects it — an unbounded-extension credential.

    The 409 is the point: a month-old unanswered invitation should be
    re-decided, not extended, and the console swaps that row's action to
    "Invite again". The client cannot work this out for itself — the lifetime
    settings are on `AuthSettings` and no endpoint exposes them — which is why
    the state travels in `context`.
    """

    created = admin_client.post(_INVITES, json={"email": "ada@example.org"})
    invite_id = created.json()["id"]

    state = admin_client.app.state  # type: ignore[attr-defined]
    state.auth_runtime = replace(
        state.auth_runtime,
        settings=state.auth_runtime.settings.model_copy(
            update={"invite_max_lifetime_s": 60}
        ),
    )

    refused = admin_client.post(f"{_INVITES}/{invite_id}/resend")

    assert refused.status_code == 409
    assert refused.json()["context"]["state"] == "expired_beyond_extension"
