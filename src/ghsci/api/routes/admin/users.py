"""``/api/v1/admin/users`` — the user table, and closing an account.

Sensitive mutations require **recent** MFA (§4.9), not merely an administrator
session: a walk-away session must not be usable to take the whole application
over.

Account deletion is asynchronous and uncancellable. The freeze is synchronous
and already destructive — sessions revoked, live invites revoked, the account
disabled — and everything after it runs on the durable ledger.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ghsci.api.auth_dependencies import AdminDep
from ghsci.api.auth_errors import AuthUnavailableProblem
from ghsci.api.dependencies import exclusive_maintenance_endpoint
from ghsci.api.errors import ProblemError
from ghsci.api.routes.admin._shared import (
    DEFAULT_ADMIN_PAGE,
    MAX_ADMIN_PAGE,
    AccountDeletionInProgressProblem,
    LastAdminProblem,
    UserNotFoundProblem,
    decode_cursor,
    encode_cursor,
    no_store,
    require_recent_mfa,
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
    UserRole,
    UserStatus,
)

router = APIRouter()


# --- problems --------------------------------------------------------


class SelfDeletionProblem(ProblemError):
    """An administrator deleting their own account would revoke their own
    session mid-operation and leave nobody able to resume it."""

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


class UserOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    display_name: str | None
    role: str
    status: str
    created_at: datetime
    last_login_at: datetime | None
    #: Whether the account has completed TOTP enrollment. An administrator
    #: whose TOTP is unconfirmed cannot use any admin route (`require_admin`
    #: denies until they enroll), so a promoted account that has not enrolled
    #: yet looks identical to a working one without this.
    totp_confirmed: bool = False


class UserPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[UserOut]
    next_cursor: str | None = None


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
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        status=user.status,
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


def _deletion_out(runtime: Any, operation: Any) -> UserDeletionOut:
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


# --- routes ----------------------------------------------------------


@router.get("/users", response_model=UserPage)
def list_users(
    request: Request,
    response: Response,
    admin: AdminDep,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_ADMIN_PAGE)] = DEFAULT_ADMIN_PAGE,
) -> UserPage:
    """Newest first, keyset-paged on ``(created_at, id)`` — the same shape as
    the invitation and access-request lists, so all three page alike."""

    runtime = runtime_for(request)
    after = decode_cursor(cursor)
    with runtime.store.repository() as repo:
        # One extra row answers "is there a next page" without a second query.
        users = repo.list_users(after=after, limit=limit + 1)
        has_more = len(users) > limit
        users = users[:limit]
        items = [
            _user_out(user, totp_confirmed=_totp_confirmed(repo, user.id))
            for user in users
        ]
    no_store(response)
    return UserPage(
        items=items,
        next_cursor=(
            encode_cursor(users[-1].created_at, str(users[-1].id))
            if has_more and users
            else None
        ),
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
    admin: AdminDep,
) -> UserOut:
    require_recent_mfa(request, admin)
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
    admin: AdminDep,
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

    require_recent_mfa(request, admin)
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
    await run_in_threadpool(_assert_no_inflight_transfer, request, str(uid))

    service = _account_deletion_service(request)
    if service is None:
        raise AuthUnavailableProblem()
    # The EXCLUSIVE lease, held across the enumeration and the write. It drains
    # project mutations already admitted, so no new project can be created for
    # this owner between reading the authoritative set and capturing it. It
    # does NOT make the two databases atomic, and nothing here pretends it
    # does: the auth.sqlite write is its own transaction, and the credential
    # paths are covered separately by `is_user_deleting`.
    try:
        async with request.app.state.maintenance.exclusive():
            operation = await run_in_threadpool(
                service.freeze,
                uid,
                email_hint=target.email_normalized,
                actor_id=admin.user.id,
            )
    except LastActiveAdminError as exc:
        raise LastAdminProblem() from exc
    audit(
        "admin.user.delete",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(uid),
        operation_id=operation.id,
    )
    no_store(response)
    return await run_in_threadpool(_deletion_out, runtime, operation)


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
    return _deletion_out(runtime, operation)


@router.post("/user-deletions/{operation_id}/resume", response_model=UserDeletionOut)
def resume_user_deletion(
    operation_id: str, request: Request, response: Response, admin: AdminDep
) -> UserDeletionOut:
    """Clear a terminal failure so the reconciler picks it up again.

    Deliberately explicit: a `terminal` error stopped retrying because
    something needs a human — a permanent EACCES does not fix itself, and
    retrying it forever hides it.
    """

    require_recent_mfa(request, admin)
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
    return _deletion_out(runtime, operation)
