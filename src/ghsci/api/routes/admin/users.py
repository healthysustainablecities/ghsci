"""``/api/v1/admin/users`` — the user table, and closing an account.

Sensitive mutations require **recent** MFA (§4.9), not merely an administrator
session: a walk-away session must not be usable to take the whole application
over.

Account deletion is asynchronous and uncancellable. The freeze is synchronous
and already destructive — sessions revoked, live invites revoked, the account
disabled — and everything after it runs on the durable ledger.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from typing import Annotated, Any

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from ghsci.api.admin_usage import (
    MAX_CONSOLE_ACCOUNTS,
    AuthSnapshot,
    activity_by_actor,
    assemble,
    project_counts,
    select_ids,
)
from ghsci.api.auth_dependencies import AdminDep, RecentAdminDep
from ghsci.api.auth_errors import NO_STORE, AuthUnavailableProblem
from ghsci.api.db_gate import DbAdmissionError
from ghsci.api.dependencies import exclusive_maintenance_endpoint
from ghsci.api.errors import ProblemError
from ghsci.api.openapi import content
from ghsci.api.routes.admin._shared import (
    AccountDeletionInProgressProblem,
    LastAdminProblem,
    UserNotFoundProblem,
    no_store,
    runtime_for,
)
from ghsci.auth.audit import audit
from ghsci.auth.emails import normalize_email
from ghsci.auth.sessions import utcnow
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import (
    LastActiveAdminError,
    UnknownUserError,
    UserDeletingError,
    UserDeletionOperation,
    UserRole,
    UserStatus,
)

router = APIRouter()


# --- problems --------------------------------------------------------


class SelfDeletionProblem(ProblemError):
    """Not through the console. An account closes itself with
    ``DELETE /auth/me``, which asks for that account's own re-authentication
    and refuses the last active administrator — the one case where nobody
    would be left able to resume a stuck deletion."""

    http_status = 409
    problem_code = "self_deletion"
    problem_title = "You cannot delete your own account"


class ConfirmationMismatchProblem(ProblemError):
    """The typed address did not match. A user id in a URL is not something an
    administrator can sanity-check, and this action has no undo."""

    http_status = 400
    problem_code = "confirmation_mismatch"
    problem_title = "The confirmation address does not match that account"


class TransferInFlightProblem(ProblemError):
    """An ownership transfer is mid-flight in EITHER direction. Deleting now
    would race a multi-step operation that is copying files between owners."""

    http_status = 409
    problem_code = "transfer_in_flight"
    problem_title = "An ownership transfer involving this account is in flight"

    def __init__(self, operation_id: str) -> None:
        self.operation_id = operation_id
        super().__init__(f"transfer {operation_id} is still in flight")

    def problem_context(self) -> dict[str, Any] | None:
        return {"operation_id": self.operation_id}


class NotResumableProblem(ProblemError):
    http_status = 409
    problem_code = "deletion_not_resumable"
    problem_title = "That deletion cannot be resumed"


# --- wire models -----------------------------------------------------


class UserUsage(BaseModel):
    """What one account is HOLDING. Not a quota: there is no limit anywhere in
    this model, and nothing refuses anything on the strength of it.

    ``None`` means NOT MEASURED / NOT AVAILABLE, never zero — no field defaults
    to 0, so a construction path that omits one cannot claim the account owns
    nothing.
    """

    # Defaulted fields here are ALWAYS serialized (FastAPI renders responses in
    # serialization mode), so the OpenAPI document must mark them required —
    # otherwise every generated client treats permanently-present fields as
    # optional and forces hand-tightening downstream.
    model_config = ConfigDict(
        extra="forbid", json_schema_serialization_defaults_required=True
    )

    #: Null when the DuckDB gate rejected the scan, or when the page was
    #: truncated and the scan was skipped.
    projects_owned: int | None = None
    #: Runs on projects that STILL EXIST: `workflow_runs` cascades from
    #: `projects`, so deleting a project takes its run history. Activity on
    #: live projects, not a lifetime total — the console labels it so.
    workflow_runs: int | None = None
    last_run_at: datetime | None = None
    #: Measured bytes, cached. Null until a sweep has run — and NEVER rendered
    #: without `storage_measured_at` beside it, because a byte count with no
    #: timestamp invites reading a month-old figure as current.
    storage_bytes: int | None = None
    storage_measured_at: datetime | None = None


class UserOut(BaseModel):
    # Defaulted fields here are ALWAYS serialized (FastAPI renders responses in
    # serialization mode), so the OpenAPI document must mark them required —
    # otherwise every generated client treats permanently-present fields as
    # optional and forces hand-tightening downstream.
    model_config = ConfigDict(
        extra="forbid", json_schema_serialization_defaults_required=True
    )

    id: uuid.UUID
    email: str
    display_name: str | None
    role: str
    status: str
    #: Already on `AuthUser` and never surfaced before this.
    email_verified: bool = False
    created_at: datetime
    last_login_at: datetime | None
    #: Whether the account has completed TOTP enrollment. An administrator
    #: whose TOTP is unconfirmed cannot use any admin route (`require_admin`
    #: denies until they enroll), so a promoted account that has not enrolled
    #: yet looks identical to a working one without this.
    totp_confirmed: bool = False
    #: None | "in_progress" | "failed". A stuck deletion is its own state
    #: because it is the one that needs an administrator to resume it.
    deletion_stage: str | None = None
    #: Defaulted because PATCH returns a UserOut built from an AuthUser alone,
    #: with no usage read behind it.
    usage: UserUsage = Field(default_factory=UserUsage)


class UserSummary(BaseModel):
    """ALWAYS global and unfiltered, and always over every account even when
    ``items`` was truncated.

    The two things it drives are alerts, not vanity metrics: ``admins_without_totp``
    counts admin accounts that ``require_admin`` refuses on every admin route,
    and ``deletion_failed`` counts frozen accounts whose data is still present.
    A summary over the newest N would report "none of either" on precisely the
    largest deployment.

    ``total == active + disabled + deleting + deletion_failed`` holds by
    construction, so the buckets visibly close.
    """

    # Defaulted fields here are ALWAYS serialized (FastAPI renders responses in
    # serialization mode), so the OpenAPI document must mark them required —
    # otherwise every generated client treats permanently-present fields as
    # optional and forces hand-tightening downstream.
    model_config = ConfigDict(
        extra="forbid", json_schema_serialization_defaults_required=True
    )

    total: int
    total_new_30d: int
    active: int
    disabled: int
    deleting: int
    deletion_failed: int
    admins: int
    admins_without_totp: int
    #: Null under degradation, alongside every row's `projects_owned`.
    projects_owned: int | None = None
    #: Projects with no owner, or an owner that no longer exists. Without it
    #: the per-account counts silently fail to sum to the project total.
    projects_unattributed: int | None = None
    #: The sum of MEASURED per-account rows — not the deployment total, which
    #: also counts unowned projects and legacy flat uploads. The tile says so
    #: and points at System -> Storage for the whole picture.
    storage_bytes: int | None = None
    storage_measured_at: datetime | None = None


class UserPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[UserOut]
    summary: UserSummary
    #: The DuckDB project scan was rejected by the gate, or skipped because the
    #: page was truncated. Project fields are null; run activity is unaffected.
    projects_partial: bool = False
    #: More accounts than the console ships in one response. `items` is the
    #: newest MAX_CONSOLE_ACCOUNTS; `summary` still counts everything.
    truncated: bool = False
    #: Deprecated, permanently null, kept for one release: assets survive 14
    #: days, so a cached old bundle still reads this and gates "Load more" on
    #: its truthiness. Removing it now would make that button re-fetch page one
    #: and append duplicate rows.
    next_cursor: None = Field(default=None, deprecated=True)


class UserDetailOut(BaseModel):
    """One account, in full.

    A wrapper rather than a bare ``UserOut`` so PR3's storage breakdown lands as
    a sibling field instead of reshaping the response.
    """

    model_config = ConfigDict(extra="forbid")

    user: UserOut
    #: Password / SSO / both. `password_hash` is nullable, so this is the answer
    #: to "how do I actually lock this person out".
    oauth_providers: list[str]
    #: The same degradation the list reports. Without it the detail page cannot
    #: render a state the list page is required to render.
    projects_partial: bool = False
    #: Null until a sweep has measured this account.
    storage: StorageBreakdown | None = None


class StorageBreakdown(BaseModel):
    """Where one account's bytes actually are, so "uploaded one huge file" and
    "runs a lot of analyses" are distinguishable."""

    model_config = ConfigDict(extra="forbid")

    total_bytes: int
    uploads_bytes: int
    project_data_bytes: int
    artifacts_bytes: int
    measured_at: datetime


class UsageRefreshStatus(BaseModel):
    """In-memory and therefore lost on restart — by design: the results are
    written in one atomic swap at the end, so a killed sweep leaves the previous
    cache intact and nothing half-applied to explain."""

    model_config = ConfigDict(extra="forbid")

    running: bool
    started_at: datetime | None = None
    finished_at: datetime | None = None
    accounts_done: int = 0
    accounts_total: int = 0
    error: str | None = None


class UsageRefreshInProgressProblem(ProblemError):
    """A sweep is already running. Ten clicks would otherwise be ten traversals
    of the same tree racing to write the same table."""

    http_status = 409
    problem_code = "usage_refresh_in_progress"
    problem_title = "A storage measurement is already running"

    def __init__(self, started_at: str) -> None:
        self.started_at = started_at
        super().__init__(f"a sweep started at {started_at} is still running")

    def problem_context(self) -> dict[str, Any] | None:
        return {"started_at": self.started_at}


class UsageUnavailableProblem(ProblemError):
    """No deployment bound — a documentation or test app."""

    http_status = 503
    problem_code = "usage_refresh_unavailable"
    problem_title = "Storage measurement is not available on this deployment"


class UserExportBody(BaseModel):
    """The ids the browser is currently showing, in its current sort order.

    Ids rather than filter parameters: search and sorting happen in the browser
    over the whole loaded set, and re-deriving them here would be a second
    implementation of the same predicates that could drift from the first.
    """

    model_config = ConfigDict(extra="forbid")

    user_ids: Annotated[list[uuid.UUID], Field(max_length=MAX_CONSOLE_ACCOUNTS)]


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: UserRole | None = None
    status: UserStatus | None = None


class OwnedProject(BaseModel):
    """One project this account owns, for the per-user list an administrator
    reads before deciding between transfer and deletion."""

    model_config = ConfigDict(extra="forbid")

    id: str
    codename: str
    name: str


class UserDeleteBody(BaseModel):
    """Typed confirmation. The address is asked for because a user id in a URL
    is not something an administrator can sanity-check, and this is the one
    action in the API with no undo."""

    model_config = ConfigDict(extra="forbid")

    confirm_email: str


class UserDeletionOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    status: str
    #: Populated once the operation stops making progress. `blocked` means a
    #: workflow is still running and it is WAITING, not failing.
    error_category: str | None = None
    detail: str | None = None
    projects_total: int = 0
    projects_deleted: int = 0
    #: There is none. A half-deleted account cannot be un-deleted, so offering
    #: a cancel would be a lie; the field exists to say so in the contract.
    cancellable: bool = False


# --- helpers ---------------------------------------------------------


def _user_out(user: Any, *, totp_confirmed: bool) -> UserOut:
    """One account's IDENTITY. `deletion_stage` and `usage` take their defaults:
    PATCH answers "what is this account now", not "what is it holding", and has
    no usage read behind it."""

    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        status=user.status,
        email_verified=user.email_verified,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
        totp_confirmed=totp_confirmed,
    )


def _totp_confirmed(repo: Any, user_id: AuthUserId) -> bool:
    credential = repo.get_totp_credential(user_id)
    return credential is not None and credential.confirmed_at is not None


def _owned_projects(request: Request, owner_id: str) -> list[OwnedProject]:
    """The AUTHORITATIVE set, read from DuckDB rather than the lazy mirror: a
    project that never ran a workflow has no control-plane row, and omitting it
    here would tell an administrator an account is empty when it is not."""

    backend = request.app.state.backend
    return [
        OwnedProject(id=str(record.id), codename=record.codename, name=record.name)
        for record in backend.project_config.list_projects()
        if getattr(record, "owner_id", None) == owner_id
    ]


def _assert_no_inflight_transfer(request: Request, user_id: str) -> None:
    """Either direction. A transfer INTO this user would hand them a project
    moments before the account that owns it disappears.

    One indexed query on the transfer ledger, not a scan of every project
    asking whether it has one: the number of transfers is what this question is
    about, and it is nearly always zero.
    """

    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        return
    active = plane.isolation.active_transfer_for_owner(user_id)
    if active is not None:
        raise TransferInFlightProblem(active.id)


def _account_deletion_service(request: Request) -> Any:
    return getattr(request.app.state, "account_deletion_service", None)


def deletion_out(runtime: Any, operation: Any) -> UserDeletionOut:
    with runtime.store.repository() as repo:
        captured = repo.captured_projects(operation.id)
    return UserDeletionOut(
        operation_id=operation.id,
        status=operation.stage,
        error_category=operation.error_category,
        detail=operation.error_message,
        projects_total=len(captured),
        projects_deleted=sum(1 for entry in captured if entry.state == "deleted"),
    )


async def freeze_account(
    request: Request, target: Any, *, actor_id: AuthUserId
) -> UserDeletionOperation:
    """Close an account: the ONE path, whoever asks.

    ``DELETE /admin/users/{id}`` and the account's own ``DELETE /auth/me`` both
    end here, so the refusals (a transfer in flight, the last active
    administrator) and the freeze itself cannot differ between them. What each
    caller checks first — typed confirmation, recent MFA, the account's own
    re-authentication — is the caller's.

    Async so it can hold the EXCLUSIVE lease across the enumeration and the
    write. It drains project mutations already admitted, so no new project can
    be created for this owner between reading the authoritative set and
    capturing it. It does NOT make the two databases atomic, and nothing here
    pretends it does: the auth.sqlite write is its own transaction, and the
    credential paths are covered separately by `is_user_deleting`. Every
    synchronous store call goes through the threadpool — a sync SQLite read on
    the event loop blocks every other request (`test_no_sync_db_on_loop`).
    """

    await run_in_threadpool(_assert_no_inflight_transfer, request, str(target.id))
    service = _account_deletion_service(request)
    if service is None:
        raise AuthUnavailableProblem()
    try:
        async with request.app.state.maintenance.exclusive():
            operation: UserDeletionOperation = await run_in_threadpool(
                service.freeze,
                target.id,
                email_hint=target.email_normalized,
                actor_id=actor_id,
            )
    except LastActiveAdminError as exc:
        raise LastAdminProblem() from exc
    return operation


# --- routes ----------------------------------------------------------


def _read_auth(request: Request) -> AuthSnapshot:
    """Everything auth.sqlite contributes, in one hop. Three queries, not one
    per row: the per-user TOTP read selects `secret_ciphertext` to answer a
    boolean, and asking it per account would pull every secret into memory."""

    runtime = runtime_for(request)
    with runtime.store.repository() as repo:
        return AuthSnapshot(
            users=repo.list_users(),
            confirmed_totp=repo.confirmed_totp_user_ids(),
            deletion_stages=repo.deletion_stages(),
        )


def _read_activity(request: Request) -> dict[str, Any] | None:
    """Runs per actor, from the control plane.

    `None` when there is no plane — an app built by `create_app` rather than
    `create_app_from_deployment`, which is a doc/test shape, not an error. It
    has to stay distinguishable from an empty result: an account missing from a
    plane that WAS read has started nothing, but with no plane at all the
    number is unknown, and reporting 0 for every account would be a lie.
    """

    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        return None
    return activity_by_actor(plane.workflow.list_actor_activity())


def _read_storage(request: Request) -> dict[str, Any]:
    """The cached per-account footprint. Cheap — one whole-table read of a
    control-plane table with one row per measured account. The WALK that fills
    it is the expensive part, and it happens in the background sweep."""

    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        return {}
    rows: dict[str, Any] = plane.user_usage.list_all()
    return rows


def _scan_projects(request: Request) -> tuple[Counter[str], int]:
    """The AUTHORITATIVE project set, from DuckDB rather than the lazy mirror:
    a project that never ran a workflow has no control-plane row, and omitting
    it would tell an administrator an account is empty when it is not."""

    backend = getattr(request.app.state, "backend", None)
    if backend is None:
        return Counter(), 0
    return project_counts(list(backend.project_config.list_projects()))


@dataclass(frozen=True, slots=True)
class _Reads:
    """The three tiers, already read. Held together so the list and the detail
    page assemble from exactly the same material and cannot disagree."""

    snapshot: AuthSnapshot
    activity: dict[str, Any] | None
    counts: Counter[str] | None
    unattributed: int | None
    storage: dict[str, Any]
    projects_partial: bool
    truncated: bool


async def _read_all(request: Request) -> _Reads:
    """`async def`, not `def`, because `gate.run` must be awaited. Every database
    read happens inside a nested sync function handed to `run_in_threadpool` or
    to the gate — `assemble` itself touches nothing, which is what makes it safe
    to call from an async body."""

    gate = request.app.state.db_gate
    snapshot = await run_in_threadpool(_read_auth, request)
    activity = await run_in_threadpool(_read_activity, request)
    storage = await run_in_threadpool(_read_storage, request)

    truncated = len(snapshot.users) > MAX_CONSOLE_ACCOUNTS
    counts: Counter[str] | None = None
    unattributed: int | None = None
    projects_partial = True
    if not truncated:
        # Skipped when truncated: per-account counts for a page that omits
        # accounts are not worth a scan that takes DuckDB's process-wide lock.
        try:
            counts, unattributed = await gate.run(
                _scan_projects, request, label="admin-users:project-counts"
            )
            projects_partial = False
        except DbAdmissionError:
            # The gate is full. Degrade rather than 503: an administrator who
            # cannot load the user table cannot disable a compromised account,
            # and the account list itself never depended on DuckDB.
            pass

    return _Reads(
        snapshot=snapshot,
        activity=activity,
        counts=counts,
        unattributed=unattributed,
        storage=storage,
        projects_partial=projects_partial,
        truncated=truncated,
    )


def _page_from(reads: _Reads) -> tuple[UserPage, list[dict[str, Any]]]:
    """The whole console in one response, plus the raw rows the export reuses."""

    items, summary, _ = assemble(
        reads.snapshot,
        reads.activity,
        reads.counts,
        reads.unattributed,
        storage=reads.storage,
        now=utcnow(),
    )
    page = UserPage(
        items=[UserOut.model_validate(row) for row in items],
        summary=UserSummary.model_validate(summary),
        projects_partial=reads.projects_partial,
        truncated=reads.truncated,
    )
    return page, items


async def _assemble_page(request: Request) -> tuple[UserPage, list[dict[str, Any]]]:
    return _page_from(await _read_all(request))


@router.get("/users", response_model=UserPage)
async def list_users(request: Request, response: Response, admin: AdminDep) -> UserPage:
    """Every account, in one response, newest first.

    No `q`, `role`, `sort`, `offset` or `limit`: search, sorting, filtering and
    pagination all happen in the browser over the loaded set. Server-side search
    would re-run the DuckDB project scan on every keystroke, and every DuckDB
    statement takes a process-wide lock — an administrator typing while an apply
    runs would interleave a full scan between that apply's statements several
    times a second. Sorting on project counts is impossible in SQL here anyway:
    they live in a different database file.

    Deliberately NOT audited. It would emit a line per mount and per refetch
    after every PATCH and DELETE, competing for the same journald retention as
    the login failures an intrusion investigation actually needs. The file that
    leaves the machine is the recordable event, and that is the export.
    """

    page, _ = await _assemble_page(request)
    no_store(response)
    return page


def _sweep_state(request: Request) -> Any:
    state = getattr(request.app.state, "usage_sweep", None)
    if state is None or getattr(request.app.state, "deployment", None) is None:
        raise UsageUnavailableProblem()
    return state


@router.post("/users/usage/refresh", response_model=UsageRefreshStatus, status_code=202)
def refresh_usage(
    request: Request, response: Response, admin: RecentAdminDep
) -> UsageRefreshStatus:
    """Start a storage sweep. 202 — the walk takes minutes.

    Recent MFA because this is the only endpoint in the surface that lets an
    unattended administrator session pin the box's I/O for that long.

    Single-flight WITHOUT a lock: this deployment runs one uvicorn worker, and
    the check-and-set below has no `await` between the read and the write, so
    nothing can interleave on the event loop. A lock would be worse than
    unnecessary — `anyio.Lock` can only be released by the task that acquired
    it, so a handler-acquires / sweep-releases design wedges permanently on the
    first refresh.
    """

    state = _sweep_state(request)
    status = state.status
    if status.running:
        raise UsageRefreshInProgressProblem(
            status.started_at.isoformat() if status.started_at else ""
        )
    status.running = True
    status.started_at = utcnow()
    status.finished_at = None
    status.error = None
    status.accounts_done = 0
    status.actor_id = str(admin.user.id)
    state.requested.set()

    audit(
        "admin.users.usage_refresh",
        request=request,
        outcome="success",
        actor_id=str(admin.user.id),
    )
    no_store(response)
    return UsageRefreshStatus.model_validate(status.snapshot())


@router.get("/users/usage/refresh", response_model=UsageRefreshStatus)
def get_usage_refresh(
    request: Request, response: Response, admin: AdminDep
) -> UsageRefreshStatus:
    """Poll the sweep. Two segments after `/users`, so `GET /users/{user_id}`
    cannot capture this path and declaration order is free."""

    state = _sweep_state(request)
    no_store(response)
    return UsageRefreshStatus.model_validate(state.status.snapshot())


def _oauth_providers(request: Request, user_id: uuid.UUID) -> list[str]:
    runtime = runtime_for(request)
    with runtime.store.repository() as repo:
        accounts = repo.list_oauth_accounts_for_user(AuthUserId(user_id))
    return sorted(account.provider for account in accounts)


@router.get("/users/{user_id}", response_model=UserDetailOut)
async def get_user(
    user_id: uuid.UUID, request: Request, response: Response, admin: AdminDep
) -> UserDetailOut:
    """One account, with the SAME numbers its row in the table shows.

    It reuses the list's reads and assembles ONE user out of them, rather than
    the cheaper-looking `_owned_projects` scan: that one bypasses the DB gate,
    and a detail page that disagreed with the row it was opened from would be
    worse than one that is occasionally degraded in the same way.

    Assembling a one-user snapshot rather than searching the list's output also
    sidesteps the console's page cap: over it the list slices, and an account
    outside that slice still has a detail page.
    """

    reads = await _read_all(request)
    user = next((u for u in reads.snapshot.users if u.id == AuthUserId(user_id)), None)
    if user is None:
        raise UserNotFoundProblem()

    items, _, _ = assemble(
        replace(reads.snapshot, users=[user]),
        reads.activity,
        reads.counts,
        reads.unattributed,
        storage=reads.storage,
        now=utcnow(),
    )
    providers = await run_in_threadpool(_oauth_providers, request, user_id)
    measured = reads.storage.get(str(user_id))
    no_store(response)
    return UserDetailOut(
        user=UserOut.model_validate(items[0]),
        oauth_providers=providers,
        projects_partial=reads.projects_partial,
        storage=None
        if measured is None
        else StorageBreakdown.model_validate(measured, from_attributes=True),
    )


#: Leading characters that make a spreadsheet treat a cell as a formula.
_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: Any) -> str:
    """One cell, safe to open in Excel or LibreOffice.

    `display_name` is free text a member sets themselves, so a value like
    ``=HYPERLINK(...)`` or ``=cmd|'/c calc'!A1`` executes on open. Quoting does
    not prevent that — the formula parser runs after the CSV parser — so a
    leading formula character is escaped with a single quote. `csv.writer` still
    handles embedded commas, quotes and newlines.
    """

    if value is None:
        return ""
    text = str(value)
    return f"'{text}" if text.startswith(_FORMULA_LEAD) else text


def _iso(value: Any) -> str:
    return "" if value is None else value.isoformat()


@router.post(
    "/users/export", response_class=Response, responses={200: content("text/csv")}
)
async def export_users(
    body: UserExportBody, request: Request, admin: RecentAdminDep
) -> Response:
    """The rows the administrator is looking at, as CSV.

    Ids in, not filter parameters: search and sorting run in the browser over
    the whole loaded set, so re-deriving them here would be a second
    implementation of the same predicates, free to drift from the first. The
    server formats, escapes and audits.

    Recent MFA, like every other consequential admin action — this is the one
    route that puts the entire member register into a file that then leaves the
    managed device.
    """

    _, page_rows = await _assemble_page(request)
    picked = select_ids(page_rows, body.user_ids)
    generated_at = utcnow()

    buf = io.StringIO()
    # A BOM, or Excel on Windows mangles every non-ASCII display name — and
    # this is a global research consortium.
    buf.write("﻿")
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "email",
            "display_name",
            "role",
            "status",
            "deletion_stage",
            "email_verified",
            "totp_confirmed",
            "created_at",
            "last_login_at",
            "projects_owned",
            "workflow_runs",
            "last_run_at",
            "generated_at",
        ]
    )
    projects_unavailable = False
    for row in picked:
        usage = row["usage"]
        projects = usage["projects_owned"]
        if projects is None:
            projects_unavailable = True
        writer.writerow(
            [
                _csv_cell(row["id"]),
                _csv_cell(row["email"]),
                _csv_cell(row["display_name"]),
                _csv_cell(row["role"]),
                _csv_cell(row["status"]),
                _csv_cell(row["deletion_stage"]),
                "true" if row["email_verified"] else "false",
                "true" if row["totp_confirmed"] else "false",
                _iso(row["created_at"]),
                _iso(row["last_login_at"]),
                # `unavailable`, never silently blank: the gate is DuckDB-only,
                # so runs keep their values and only this column degrades.
                "unavailable" if projects is None else projects,
                usage["workflow_runs"],
                _iso(usage["last_run_at"]),
                generated_at.isoformat(),
            ]
        )
    if projects_unavailable:
        writer.writerow([f"# project counts unavailable at {generated_at.isoformat()}"])

    digest = sha256(
        ",".join(sorted(str(row["id"]) for row in picked)).encode()
    ).hexdigest()[:16]
    audit(
        "admin.users.exported",
        request=request,
        outcome="success",
        reason=f"rows={len(picked)} full={len(picked) == len(page_rows)} ids={digest}",
    )

    stem = f"ghsci-users-{generated_at.strftime('%Y%m%dT%H%MZ')}"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{stem}.csv"',
            # A directly-returned Response does not pick up the injected
            # response's headers the way a model return does.
            "Cache-Control": NO_STORE,
        },
    )


@router.get("/users/{user_id}/projects", response_model=list[OwnedProject])
async def list_user_projects(
    user_id: uuid.UUID, request: Request, response: Response, admin: AdminDep
) -> list[OwnedProject]:
    """What this account owns — what an administrator needs before choosing
    between transferring the projects out and deleting them with the account."""

    runtime = runtime_for(request)

    def _load() -> list[OwnedProject]:
        with runtime.store.repository() as repo:
            repo.get_user(AuthUserId(user_id))  # -> 404 if unknown
        return _owned_projects(request, str(user_id))

    try:
        projects = await run_in_threadpool(_load)
    except UnknownUserError as exc:
        raise UserNotFoundProblem() from exc
    no_store(response)
    return projects


@router.patch("/users/{user_id}", response_model=UserOut)
def patch_user(
    user_id: uuid.UUID,
    body: UserPatch,
    request: Request,
    response: Response,
    admin: RecentAdminDep,
) -> UserOut:
    runtime = runtime_for(request)
    now = utcnow()
    uid = AuthUserId(user_id)
    try:
        with runtime.store.repository() as repo:
            with repo.transaction():
                user = repo.get_user(uid)
                if body.role is not None and body.role != user.role:
                    user = repo.set_role(uid, body.role)
                    if body.role == "admin":
                        # Promotion forces re-enrollment + kills stale sessions
                        # (§4.9): the new admin has no confirmed TOTP yet, so
                        # require_admin already denies until they enroll.
                        repo.revoke_sessions_for_user(uid, now)
                if body.status is not None and body.status != user.status:
                    user = repo.set_status(uid, body.status)
                    if body.status == "disabled":
                        repo.revoke_sessions_for_user(uid, now)
                        # Revoked, not just refused while disabled: enabling
                        # the account again must not bring a script's token
                        # back with it (§4.10).
                        repo.revoke_access_tokens_for_user(uid, at=now)
            confirmed = _totp_confirmed(repo, uid)
    except UnknownUserError as exc:
        raise UserNotFoundProblem() from exc
    except LastActiveAdminError as exc:
        raise LastAdminProblem() from exc
    except UserDeletingError as exc:
        raise AccountDeletionInProgressProblem() from exc
    audit(
        "admin.user.update",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(uid),
        role=body.role,
        reason=body.status,
    )
    no_store(response)
    return _user_out(user, totp_confirmed=confirmed)


@router.delete("/users/{user_id}", status_code=202, response_model=UserDeletionOut)
@exclusive_maintenance_endpoint
async def delete_user(
    user_id: uuid.UUID,
    body: UserDeleteBody,
    request: Request,
    response: Response,
    admin: RecentAdminDep,
) -> UserDeletionOut:
    """Close an account and everything it owns. **202, and uncancellable.**

    Asynchronous because it deletes projects, project databases, artifacts and
    uploads before the identity — minutes of work that must survive a restart.
    The freeze is synchronous and destructive on its own: sessions are revoked,
    live invites for the address are revoked, and the account is disabled
    before this returns.

    ``409`` for the last active administrator, for self-deletion, and for an
    in-flight ownership transfer — including one transferring a project TO this
    user, which would hand them a project moments before their account goes.
    """

    runtime = runtime_for(request)
    uid = AuthUserId(user_id)
    if uid == admin.user.id:
        raise SelfDeletionProblem()

    # Every synchronous store call in this handler goes through the threadpool:
    # the route is async so it can hold the exclusive lease across the freeze,
    # and a sync SQLite read on the event loop blocks every other request.
    # `test_no_sync_db_on_loop` enforces this structurally.
    def _load_target() -> Any:
        with runtime.store.repository() as repo:
            return repo.get_user(uid)

    try:
        target = await run_in_threadpool(_load_target)
    except UnknownUserError as exc:
        raise UserNotFoundProblem() from exc
    if normalize_email(body.confirm_email) != target.email_normalized:
        raise ConfirmationMismatchProblem()
    operation = await freeze_account(request, target, actor_id=admin.user.id)
    audit(
        "admin.user.delete",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(uid),
        operation_id=operation.id,
    )
    no_store(response)
    return await run_in_threadpool(deletion_out, runtime, operation)


@router.get("/user-deletions/{operation_id}", response_model=UserDeletionOut)
def get_user_deletion(
    operation_id: str, request: Request, response: Response, admin: AdminDep
) -> UserDeletionOut:
    """Follow an account deletion. Readable AFTER the user and their projects
    are gone — the operation outlives its target by design."""

    runtime = runtime_for(request)
    with runtime.store.repository() as repo:
        operation = repo.get_user_deletion(operation_id)
    if operation is None:
        raise NotFoundError(f"no deletion operation {operation_id}")
    no_store(response)
    return deletion_out(runtime, operation)


@router.post("/user-deletions/{operation_id}/resume", response_model=UserDeletionOut)
def resume_user_deletion(
    operation_id: str, request: Request, response: Response, admin: RecentAdminDep
) -> UserDeletionOut:
    """Clear a terminal failure so the reconciler picks it up again.

    Deliberately explicit: a `terminal` error stopped retrying because
    something needs a human — a permanent EACCES does not fix itself, and
    retrying it forever hides it.
    """

    runtime = runtime_for(request)
    now = utcnow()
    with runtime.store.repository() as repo:
        operation = repo.get_user_deletion(operation_id)
        if operation is None:
            raise NotFoundError(f"no deletion operation {operation_id}")
        if operation.stage == "done":
            raise NotResumableProblem("the deletion already completed")
        repo.reopen_user_deletion(operation_id, at=now)
        operation = repo.get_user_deletion(operation_id)
    assert operation is not None  # noqa: S101 - just written
    audit(
        "admin.user.delete.resume",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(operation.target_user_id),
        operation_id=operation_id,
    )
    no_store(response)
    return deletion_out(runtime, operation)
