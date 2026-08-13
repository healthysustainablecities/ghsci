"""Tier 2 — the pure assembly behind the administration console.

Everything here is a pure function over already-fetched data, which is the whole
point of ``admin_usage``: the route does three reads on threads and hands the
results in, so none of this needs a database, a request or a clock.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from ghsci.api.admin_usage import (
    MAX_CONSOLE_ACCOUNTS,
    AuthSnapshot,
    activity_by_actor,
    assemble,
    collapse_deletion_stage,
    display_status,
    project_counts,
    select_ids,
    summarize,
)
from ghsci.api.routes.admin.users import _csv_cell
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import AuthUser
from ghsci.storage.interfaces.workflow import ActorActivity

NOW = datetime(2026, 8, 10, 12, 0, tzinfo=UTC)


def _user(
    *,
    email: str = "a@example.org",
    role: str = "member",
    status: str = "active",
    created_at: datetime | None = None,
) -> AuthUser:
    return AuthUser(
        id=AuthUserId(uuid.uuid4()),
        email=email,
        email_normalized=email,
        email_verified=True,
        role=role,
        status=status,
        created_at=created_at or NOW,
        password_hash="$argon2id$never-leaves-the-assembly",
    )


class _Record:
    def __init__(self, owner_id: str | None) -> None:
        self.owner_id = owner_id


# --- the credential fence --------------------------------------------


def test_auth_snapshot_is_not_a_wire_model() -> None:
    """The structural half of the fence.

    ``AuthSnapshot`` holds ``AuthUser``, which carries ``password_hash``. Making
    it a ``BaseModel`` is what would let somebody return it from a route later
    and ship every Argon2 hash in the installation.
    """

    assert not issubclass(AuthSnapshot, BaseModel)


def test_assembled_rows_carry_no_credential() -> None:
    user = _user()
    items, _, _ = assemble(
        AuthSnapshot(users=[user], confirmed_totp=set(), deletion_stages={}),
        {},
        None,
        None,
        now=NOW,
    )
    assert "password_hash" not in items[0]
    assert "$argon2" not in repr(items)


# --- deletion stage ---------------------------------------------------


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        (None, None),
        ("done", None),
        ("frozen", "in_progress"),
        ("projects_deleted", "in_progress"),
        ("uploads_removed", "in_progress"),
        ("failed", "failed"),
    ],
)
def test_every_stored_stage_collapses(stored: str | None, shown: str | None) -> None:
    """All five stored stages, so a new one cannot be added without a decision
    here. ``failed`` stays distinct because it is the state that needs an
    administrator to resume the operation."""

    assert collapse_deletion_stage(stored) == shown  # type: ignore[arg-type]


def test_deletion_wins_over_status_in_the_displayed_value() -> None:
    """A frozen account is `disabled` in the identity table. Showing it as
    "Disabled" would make it indistinguishable from a suspended one."""

    assert display_status("active", None) == "active"
    assert display_status("disabled", None) == "disabled"
    assert display_status("disabled", "in_progress") == "deleting"
    assert display_status("disabled", "failed") == "deletion_failed"


# --- counting ---------------------------------------------------------


def test_unowned_projects_are_counted_separately_not_dropped() -> None:
    """``owner_id IS NULL`` is reachable, so per-account counts cannot sum to
    the project total on their own. Dropping the remainder would leave an
    administrator with a smaller number and no way to find the difference."""

    counts, unattributed = project_counts(
        [_Record("a"), _Record("a"), _Record("b"), _Record(None)]
    )
    assert counts == {"a": 2, "b": 1}
    assert unattributed == 1


def test_the_anonymous_actor_is_dropped() -> None:
    """Runs started while auth was disabled belong to no account."""

    rows = [
        ActorActivity(created_by="api", workflow_runs=9),
        ActorActivity(created_by="u1", workflow_runs=2, last_run_at=NOW),
    ]
    assert set(activity_by_actor(rows)) == {"u1"}


def test_the_buckets_close_over_every_account() -> None:
    """total == active + disabled + deleting + deletion_failed, by
    construction: classify on the deletion stage first, then on status."""

    users = [
        _user(email="a@x.org"),
        _user(email="b@x.org", status="disabled"),
        _user(email="c@x.org", status="disabled"),
        _user(email="d@x.org", status="disabled"),
    ]
    stages = {users[2].id: "frozen", users[3].id: "failed"}
    summary = summarize(
        users,
        confirmed_totp=set(),
        deletion_stages=stages,  # type: ignore[arg-type]
        counts=None,
        unattributed=None,
        now=NOW,
    )

    assert summary["total"] == 4
    assert summary["active"] == 1
    assert summary["disabled"] == 1
    assert summary["deleting"] == 1
    assert summary["deletion_failed"] == 1
    assert (
        summary["total"]
        == summary["active"]
        + summary["disabled"]
        + summary["deleting"]
        + summary["deletion_failed"]
    )


def test_an_admin_without_confirmed_totp_is_counted() -> None:
    """Not a vanity metric: ``require_admin`` refuses these accounts on every
    admin route, so the row looks like a working administrator and is not one."""

    healthy = _user(email="ok@x.org", role="admin")
    broken = _user(email="no@x.org", role="admin")
    summary = summarize(
        [healthy, broken],
        confirmed_totp={healthy.id},
        deletion_stages={},
        counts=None,
        unattributed=None,
        now=NOW,
    )
    assert summary["admins"] == 2
    assert summary["admins_without_totp"] == 1


def test_only_recent_accounts_count_as_new() -> None:
    summary = summarize(
        [
            _user(email="new@x.org", created_at=NOW - timedelta(days=3)),
            _user(email="old@x.org", created_at=NOW - timedelta(days=90)),
        ],
        confirmed_totp=set(),
        deletion_stages={},
        counts=None,
        unattributed=None,
        now=NOW,
    )
    assert summary["total"] == 2
    assert summary["total_new_30d"] == 1


# --- truncation -------------------------------------------------------


def test_truncation_slices_items_but_never_the_summary() -> None:
    """The regression this test exists for: counting over the sliced page makes
    the two alerts — administrators without TOTP, stuck deletions — silently
    under-report on exactly the largest deployment.
    """

    users = [_user(email=f"u{i}@x.org") for i in range(MAX_CONSOLE_ACCOUNTS + 5)]
    users[0] = _user(email="broken-admin@x.org", role="admin")
    items, summary, truncated = assemble(
        AuthSnapshot(users=users, confirmed_totp=set(), deletion_stages={}),
        {},
        None,
        None,
        now=NOW,
    )

    assert truncated is True
    assert len(items) == MAX_CONSOLE_ACCOUNTS
    assert summary["total"] == MAX_CONSOLE_ACCOUNTS + 5
    assert summary["admins_without_totp"] == 1


# --- degradation ------------------------------------------------------


def test_no_control_plane_is_unknown_runs_not_zero_runs() -> None:
    """An account missing from a plane that WAS read has started nothing: 0.
    No plane at all is unknown: None. Collapsing the two would report "no
    activity" for every account on a deployment whose plane was not wired."""

    user = _user()
    unknown, _, _ = assemble(
        AuthSnapshot(users=[user], confirmed_totp=set(), deletion_stages={}),
        None,
        None,
        None,
        now=NOW,
    )
    measured, _, _ = assemble(
        AuthSnapshot(users=[user], confirmed_totp=set(), deletion_stages={}),
        {},
        None,
        None,
        now=NOW,
    )

    assert unknown[0]["usage"]["workflow_runs"] is None
    assert measured[0]["usage"]["workflow_runs"] == 0


def test_a_rejected_scan_nulls_projects_and_leaves_runs_alone() -> None:
    """The gate is DuckDB-only. Run activity comes from control-plane SQLite
    and did not fail, so nulling it too would lose data for no reason during
    exactly the incident this degradation exists to survive."""

    user = _user()
    activity = {str(user.id): ActorActivity(created_by=str(user.id), workflow_runs=7)}
    items, summary, _ = assemble(
        AuthSnapshot(users=[user], confirmed_totp=set(), deletion_stages={}),
        activity,
        None,
        None,
        now=NOW,
    )

    assert items[0]["usage"]["projects_owned"] is None
    assert items[0]["usage"]["workflow_runs"] == 7
    assert summary["projects_owned"] is None


def test_an_account_with_no_projects_reports_zero_not_null() -> None:
    """Null means "not measured"; zero means "measured, owns nothing". A
    console that conflated them would hide the degradation."""

    user = _user()
    items, _, _ = assemble(
        AuthSnapshot(users=[user], confirmed_totp=set(), deletion_stages={}),
        {},
        project_counts([])[0],
        0,
        now=NOW,
    )
    assert items[0]["usage"]["projects_owned"] == 0


# --- export selection -------------------------------------------------


def test_export_preserves_the_requested_order_and_skips_the_unknown() -> None:
    """ "In current sort order" on the button is only true if the server emits
    rows in the order it received them. Unknown ids are skipped because the
    list a browser holds can go stale between load and export."""

    a, b = _user(email="a@x.org"), _user(email="b@x.org")
    items, _, _ = assemble(
        AuthSnapshot(users=[a, b], confirmed_totp=set(), deletion_stages={}),
        {},
        None,
        None,
        now=NOW,
    )
    picked = select_ids(items, [b.id, uuid.uuid4(), a.id, b.id])
    assert [row["email"] for row in picked] == ["b@x.org", "a@x.org"]


# --- CSV hardening ----------------------------------------------------


@pytest.mark.parametrize("lead", ["=", "+", "-", "@", "\t", "\r"])
def test_a_formula_lead_is_neutralized(lead: str) -> None:
    """``display_name`` is free text a member sets themselves, and
    ``=cmd|'/c calc'!A1`` executes when the file is opened. CSV quoting does not
    stop it: the formula parser runs after the CSV parser."""

    assert _csv_cell(f"{lead}HYPERLINK()").startswith("'")


def test_ordinary_cells_are_untouched_and_none_is_empty() -> None:
    assert _csv_cell("ada@example.org") == "ada@example.org"
    assert _csv_cell(None) == ""
