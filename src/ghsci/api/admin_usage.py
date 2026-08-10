"""Per-account usage for the administration console, assembled from three
places that cannot be joined.

Users live in ``data/auth.sqlite``. The AUTHORITATIVE project set lives in the
DuckDB global tier — not the lazy control-plane mirror, because a project that
never ran a workflow has no mirror row. Workflow runs live in control-plane
SQLite. Three database files, no cross-file SQL, so the merge happens here in
Python keyed by owner id.

**Nothing here is a quota.** There is no limit, no ceiling and no refusal path:
these numbers are read by a human deciding what to do about an account, and
every decision they inform is that human's.

``assemble`` is deliberately **pure** — it reads no database. The route does the
three reads, each on a thread, and hands the results in. That is what makes it
safe to call from an async handler, and it is the reason ``AuthSnapshot``
carries ``AuthUser`` rather than something already projected.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import AuthUser, UserDeletionStage
from ghsci.storage.interfaces.workflow import ActorActivity

#: The console loads every account in one response and filters in the browser.
#: Past this it slices `items` and says so, rather than shipping a body no
#: browser will sort happily. The SUMMARY still counts everything.
MAX_CONSOLE_ACCOUNTS = 5000

#: `created_by` for a run started while auth was disabled (§6.2). It belongs to
#: no account, so it is dropped rather than attributed.
ANONYMOUS_ACTOR = "api"

_NEW_ACCOUNT_WINDOW = timedelta(days=30)


@dataclass(frozen=True, slots=True)
class AuthSnapshot:
    """Everything ``auth.sqlite`` contributes, read in one hop.

    A plain frozen dataclass, deliberately **not** a Pydantic model and never a
    ``response_model``: it holds ``AuthUser``, which carries ``password_hash``.
    ``assemble`` is its only reader, and the ``UserOut`` it builds is the only
    thing that leaves this module. A structural test asserts this is not a
    ``BaseModel`` — that is what stops someone returning it from a route later.
    """

    users: list[AuthUser]
    confirmed_totp: set[AuthUserId]
    deletion_stages: dict[AuthUserId, UserDeletionStage]


def collapse_deletion_stage(stage: UserDeletionStage | None) -> str | None:
    """The five stored stages as the three the console distinguishes.

    ``failed`` is its own state because it is the one that needs an
    administrator: the account is frozen, its data is undeleted, and
    ``POST /admin/user-deletions/{id}/resume`` is the fix. A boolean built on
    the repository's ``is_user_deleting`` would hide it — that tests
    ``stage <> 'done'``, the fail-closed freeze predicate, which counts a stuck
    deletion as one in progress.
    """

    if stage is None or stage == "done":
        return None
    return "failed" if stage == "failed" else "in_progress"


def display_status(status: str, deletion_stage: str | None) -> str:
    """The single value the Status pill, the status filter and the Status sort
    all read, so those three cannot disagree.

    Deletion wins over ``status``: a frozen account is ``disabled`` in the
    identity table, but "Deleting" is what an administrator needs to see.
    """

    if deletion_stage is None:
        return status
    return "deletion_failed" if deletion_stage == "failed" else "deleting"


def project_counts(records: list[object]) -> tuple[Counter[str], int]:
    """Projects per owner, plus the count belonging to nobody.

    One scan and a ``Counter`` rather than a ``GROUP BY`` on the repository:
    both scan the table once and both take DuckDB's process-wide lock once, and
    ``ProjectConfigRepository`` is the only entry in ``GLOBAL_PORT_PROTOCOLS``,
    where every added method generates a surface test.

    ``owner_id IS NULL`` is reachable — ``adopt_unowned_projects`` exists to fix
    it — so the unattributed count is returned rather than dropped. Without it
    the per-account numbers silently fail to sum to the project total and an
    administrator has no way to find the difference.
    """

    counts: Counter[str] = Counter()
    unattributed = 0
    for record in records:
        owner = getattr(record, "owner_id", None)
        if owner is None:
            unattributed += 1
        else:
            counts[str(owner)] += 1
    return counts, unattributed


def activity_by_actor(rows: list[ActorActivity]) -> dict[str, ActorActivity]:
    """Keyed by actor, with the anonymous actor dropped.

    An actor absent from the result has genuinely started nothing — the
    ``GROUP BY`` covers the whole plane — so callers render 0, not "unknown".
    That is only true when there IS a plane; ``None`` is how its absence
    travels (see ``assemble``).
    """

    return {row.created_by: row for row in rows if row.created_by != ANONYMOUS_ACTOR}


def _is_new(created_at: datetime, *, now: datetime) -> bool:
    return created_at >= now - _NEW_ACCOUNT_WINDOW


def summarize(
    users: list[AuthUser],
    *,
    confirmed_totp: set[AuthUserId],
    deletion_stages: dict[AuthUserId, UserDeletionStage],
    counts: Counter[str] | None,
    unattributed: int | None,
    now: datetime,
) -> dict[str, Any]:
    """Counts over **every** account, never over the sliced page.

    The two things this drives are alerts — ``admins_without_totp`` and
    ``deletion_failed`` — so a summary computed over the newest N would report
    "no stuck deletions, no unenrolled admins" on precisely the largest
    deployment. Truncation is a page limit, never a counting limit.

    Each account lands in exactly one of active/disabled/deleting/
    deletion_failed: classify on the deletion stage first, then on status. That
    is what makes ``total == active + disabled + deleting + deletion_failed``
    hold by construction, so an administrator can see that the buckets close.
    """

    buckets: Counter[str] = Counter()
    admins = 0
    admins_without_totp = 0
    new_30d = 0
    for user in users:
        stage = collapse_deletion_stage(deletion_stages.get(user.id))
        buckets[display_status(user.status, stage)] += 1
        if user.role == "admin":
            admins += 1
            if user.id not in confirmed_totp:
                admins_without_totp += 1
        if _is_new(user.created_at, now=now):
            new_30d += 1

    return {
        "total": len(users),
        "total_new_30d": new_30d,
        "active": buckets["active"],
        "disabled": buckets["disabled"],
        "deleting": buckets["deleting"],
        "deletion_failed": buckets["deletion_failed"],
        "admins": admins,
        "admins_without_totp": admins_without_totp,
        "projects_owned": None if counts is None else sum(counts.values()),
        "projects_unattributed": unattributed,
    }


def assemble(
    snapshot: AuthSnapshot,
    activity: dict[str, ActorActivity] | None,
    counts: Counter[str] | None,
    unattributed: int | None,
    *,
    now: datetime,
) -> tuple[list[dict[str, Any]], dict[str, Any], bool]:
    """``(items, summary, truncated)`` as plain dicts the route turns into wire
    models.

    Pure: no database access, no request, no clock of its own. ``now`` is passed
    so the 30-day counter is testable.

    ``items`` is sliced to ``MAX_CONSOLE_ACCOUNTS`` — ``list_users`` is already
    ``ORDER BY created_at DESC, id DESC``, so this is a slice, not a sort — while
    every counter in ``summarize`` runs over the whole set.
    """

    truncated = len(snapshot.users) > MAX_CONSOLE_ACCOUNTS
    summary = summarize(
        snapshot.users,
        confirmed_totp=snapshot.confirmed_totp,
        deletion_stages=snapshot.deletion_stages,
        counts=counts,
        unattributed=unattributed,
        now=now,
    )

    items: list[dict[str, Any]] = []
    for user in snapshot.users[:MAX_CONSOLE_ACCOUNTS]:
        actor = None if activity is None else activity.get(str(user.id))
        items.append(
            {
                "id": user.id,
                "email": user.email,
                "display_name": user.display_name,
                "role": user.role,
                "status": user.status,
                "email_verified": user.email_verified,
                "created_at": user.created_at,
                "last_login_at": user.last_login_at,
                "totp_confirmed": user.id in snapshot.confirmed_totp,
                "deletion_stage": collapse_deletion_stage(
                    snapshot.deletion_stages.get(user.id)
                ),
                "usage": {
                    # None is NOT MEASURED / NOT AVAILABLE, never zero. The
                    # gate is DuckDB-only, so a rejection nulls the project
                    # count and leaves run activity untouched.
                    "projects_owned": (
                        None if counts is None else counts.get(str(user.id), 0)
                    ),
                    # An actor missing from a plane that WAS read has started
                    # nothing: 0. No plane at all is unknown: None. Collapsing
                    # the two would report "no activity" for every account on a
                    # deployment whose control plane simply was not wired.
                    "workflow_runs": (
                        None
                        if activity is None
                        else (0 if actor is None else actor.workflow_runs)
                    ),
                    "last_run_at": None if actor is None else actor.last_run_at,
                },
            }
        )
    return items, summary, truncated


def select_ids(
    items: list[dict[str, Any]], wanted: list[uuid.UUID]
) -> list[dict[str, Any]]:
    """The rows the client asked to export, **in the order it asked for them**,
    so "current sort order" on the button means what it says.

    Unknown ids are skipped rather than refused: the list the browser holds can
    go stale between load and export, and a 404 for a just-deleted account is a
    worse outcome than a file with one fewer row. Duplicates collapse.
    """

    by_id = {str(row["id"]): row for row in items}
    seen: set[str] = set()
    picked: list[dict[str, Any]] = []
    for wanted_id in wanted:
        key = str(wanted_id)
        if key in by_id and key not in seen:
            seen.add(key)
            picked.append(by_id[key])
    return picked
