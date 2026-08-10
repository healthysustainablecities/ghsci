"""``/api/v1/admin`` — invites and user administration (§9.4).

Every route requires an active, TOTP-confirmed administrator (``AdminDep``).
Sensitive mutations — role/status changes, deletion, issuing recovery invites
— additionally require **recent** MFA (§4.9): a fresh password or TOTP
verification within the configured window, so a walk-away session cannot be
used to take the whole application over.

Ownership transfer lives here too, and it is a single endpoint over a durable
resumable operation (§6.5) rather than a bare owner update: transferring a
project moves the uploads it references into the destination owner's root, so
the endpoint and the service that copies files landed together. There is
exactly one transfer path.
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr
from starlette.concurrency import run_in_threadpool

from ghsci.api.auth_dependencies import (
    AdminDep,
    AuthRuntime,
    Identity,
    get_auth_runtime,
)
from ghsci.api.auth_errors import NO_STORE, AuthUnavailableProblem
from ghsci.api.dependencies import exclusive_maintenance_endpoint
from ghsci.api.errors import ProblemError
from ghsci.api.pagination import InvalidCursorError
from ghsci.api.transfer_service import OwnershipTransferService, TransferRefused
from ghsci.auth.audit import audit
from ghsci.auth.emails import normalize_email
from ghsci.auth.linking import domain_allowed
from ghsci.auth.mail import DeliveryOutcome, Invitation, InvitationDelivery
from ghsci.auth.passwords import hash_token, new_token
from ghsci.auth.sessions import utcnow
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import (
    AccessRequest,
    AuthStoreUnavailableError,
    DuplicatePendingInviteError,
    InvitePurpose,
    LastActiveAdminError,
    UnknownInviteError,
    UnknownUserError,
    UserRole,
    UserStatus,
)
from ghsci.storage.interfaces.project_config import UnknownProjectError

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


# --- problems --------------------------------------------------------


class PendingInviteProblem(ProblemError):
    http_status = 409
    problem_code = "invite_pending"
    problem_title = "A pending invite already exists for this address"


class DomainNotAllowedProblem(ProblemError):
    http_status = 400
    problem_code = "domain_not_allowed"
    problem_title = "Email domain is not permitted"


class LastAdminProblem(ProblemError):
    http_status = 409
    problem_code = "last_active_admin"
    problem_title = "Cannot remove the last active administrator"


class UserNotFoundProblem(ProblemError):
    http_status = 404
    problem_code = "user_not_found"
    problem_title = "User not found"


class InviteNotFoundProblem(ProblemError):
    http_status = 404
    problem_code = "invite_not_found"
    problem_title = "Invite not found"


class OwnsProjectsProblem(ProblemError):
    http_status = 409
    problem_code = "user_owns_projects"
    problem_title = "User still owns projects"
    problem_detail = (
        "Reassign or delete this user's projects before deleting the account "
        "(prefer disabling, which preserves ownership and run attribution)."
    )


class TransferRefusedProblem(ProblemError):
    http_status = 409
    problem_code = "transfer_refused"
    problem_title = "Ownership transfer refused"


class TransferTargetProblem(ProblemError):
    http_status = 400
    problem_code = "transfer_target_invalid"
    problem_title = "Destination user cannot receive projects"
    problem_detail = (
        "The destination must be an existing, active account — a disabled or "
        "unknown user would leave the project unreachable."
    )


class RecentMfaRequiredProblem(ProblemError):
    http_status = 403
    problem_code = "recent_mfa_required"
    problem_title = "Recent authentication required"
    problem_detail = (
        "This administrative action requires recent authentication; verify "
        "your authenticator again and retry."
    )


# --- wire models -----------------------------------------------------


class InviteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    role: UserRole = "member"
    purpose: InvitePurpose = "invite"


class InviteOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    role: str
    purpose: str
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None


class InviteCreated(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    #: ALWAYS returned, whatever delivery did. The invite exists either way,
    #: and withholding the URL after a failed send would leave the
    #: administrator with an invite they cannot pass on.
    invite_url: str
    #: `manual` — nothing was sent, hand it over yourself. `sent` — delivered.
    #: `failed` — the invite EXISTS and delivery did not; use the URL.
    delivery: DeliveryOutcome
    expires_at: datetime


class UserOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    display_name: str | None
    role: str
    status: str
    created_at: datetime
    last_login_at: datetime | None


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: UserRole | None = None
    status: UserStatus | None = None


class TransferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dst_owner_id: uuid.UUID
    idempotency_key: str
    """Supplied by the caller so a retry after a timeout resumes the SAME
    operation instead of starting a second one over the same files."""


class TransferOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    project_id: str
    dst_owner_id: str
    state: str


# --- helpers ---------------------------------------------------------


def _runtime(request: Request) -> AuthRuntime:
    runtime = get_auth_runtime(request)
    if runtime is None:  # pragma: no cover - admin router only mounts with auth
        raise AuthUnavailableProblem()
    return runtime


def _require_recent_mfa(request: Request, admin: Identity) -> None:
    runtime = _runtime(request)
    if not runtime.sessions.has_recent_mfa(admin.session, now=utcnow()):
        raise RecentMfaRequiredProblem()


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = NO_STORE


def _invite_url(request: Request, raw_token: str) -> str:
    runtime = _runtime(request)
    base = runtime.settings.public_base_url
    prefix = str(base).rstrip("/") if base is not None else ""
    return f"{prefix}/invite#token={raw_token}"


def _domain_allowed(runtime: AuthRuntime, email_normalized: str) -> bool:
    """The §4.7 rule, applied to an invite. Shared with OAuth sign-in so the
    two doors into this deployment cannot disagree about who may come in."""

    return domain_allowed(email_normalized, runtime.settings.allowed_email_domains)


#: Page size ceiling for the admin queue. A cursor endpoint with no cap is a
#: way to ask the server to serialize the whole table in one response.
_MAX_ACCESS_REQUEST_PAGE = 200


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


class AccessRequestNotPendingProblem(ProblemError):
    """Two administrators worked the same row. The loser is told rather than
    silently overwriting the winner — or, worse, issuing a second invite."""

    http_status = 409
    problem_code = "access_request_not_pending"
    problem_title = "That access request has already been handled"

    def __init__(self, current_status: str) -> None:
        self.current_status = current_status
        super().__init__(f"the request is already {current_status}")

    def problem_context(self) -> dict[str, Any] | None:
        return {"status": self.current_status}


def _encode_access_cursor(row: AccessRequest) -> str:
    return base64.urlsafe_b64encode(
        json.dumps([row.created_at.isoformat(), row.id]).encode()
    ).decode()


def _decode_access_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if not cursor:
        return None
    try:
        created_at, row_id = json.loads(base64.urlsafe_b64decode(cursor))
        return datetime.fromisoformat(created_at), str(row_id)
    except Exception as exc:  # noqa: BLE001 - an opaque cursor is client input
        raise InvalidCursorError("access-request cursor is not readable") from exc


def _deliver_invite(
    runtime: Any,
    request: Request,
    email: str,
    invite_url: str,
    purpose: str,
    expires_at: datetime,
) -> DeliveryOutcome:
    """The ONE place an invite is handed to delivery.

    No thread and no queue. A sync FastAPI handler already runs in the worker
    threadpool, so a bounded SMTP call blocks that worker and nothing else;
    spawning a thread per email would add an unbounded pool to save nothing.

    The URL is passed in rather than rebuilt, so the address that was delivered
    and the one returned to the administrator cannot diverge. Neither the URL
    nor the rendered message is ever logged — the audit record says delivery
    was attempted, to whom, and what happened.
    """

    delivery: InvitationDelivery = runtime.invitations
    outcome = delivery.deliver(
        Invitation(
            email=email,
            invite_url=invite_url,
            purpose=purpose,
            expires_at_text=expires_at.strftime("%d %B %Y at %H:%M UTC"),
        )
    )
    if outcome != "manual":
        # `audit`'s own vocabulary is success/failure/denied; the delivery's is
        # manual/sent/failed. Mapped rather than overloaded, so an alerting
        # rule matching `outcome="failure"` catches an undelivered invitation
        # alongside every other failure, and `delivery` keeps the specific
        # word for a human reading the record.
        audit(
            "admin.invite.deliver",
            request=request,
            outcome="success" if outcome == "sent" else "failure",
            target_email=email,
            delivery=outcome,
        )
    return outcome


# --- invites ---------------------------------------------------------


@router.post("/invites", status_code=201, response_model=InviteCreated)
def create_invite(
    body: InviteCreate, request: Request, response: Response, admin: AdminDep
) -> InviteCreated:
    _require_recent_mfa(request, admin)
    runtime = _runtime(request)
    now = utcnow()
    from datetime import timedelta

    email = normalize_email(body.email)
    if not _domain_allowed(runtime, email):
        raise DomainNotAllowedProblem()
    raw = new_token()
    try:
        with runtime.store.repository() as repo:
            invite = repo.create_invite(
                invite_id=AuthInviteId(uuid.uuid4()),
                email_normalized=email,
                token_hash=hash_token(raw),
                role=body.role,
                purpose=body.purpose,
                invited_by=admin.user.id,
                created_at=now,
                expires_at=now + timedelta(seconds=runtime.settings.invite_ttl_s),
            )
    except DuplicatePendingInviteError as exc:
        raise PendingInviteProblem() from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc
    audit(
        "admin.invite.create",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite.id),
        target_email=email,
        role=body.role,
        purpose=body.purpose,
    )
    # AFTER the invite has committed, and after its own audit record. Delivery
    # is a separate act with a separate outcome: an invite that exists but was
    # not delivered is a normal, recoverable state, and rolling the creation
    # back because a mail server was down would be the wrong repair.
    invite_url = _invite_url(request, raw)
    delivery = _deliver_invite(
        runtime, request, email, invite_url, body.purpose, invite.expires_at
    )
    _no_store(response)
    return InviteCreated(
        id=invite.id,
        invite_url=invite_url,
        expires_at=invite.expires_at,
        delivery=delivery,
    )


@router.get("/invites", response_model=list[InviteOut])
def list_invites(
    request: Request, response: Response, admin: AdminDep
) -> list[InviteOut]:
    runtime = _runtime(request)
    with runtime.store.repository() as repo:
        invites = repo.list_invites()
    _no_store(response)
    return [
        InviteOut(
            id=i.id,
            email=i.email_normalized,
            role=i.role,
            purpose=i.purpose,
            expires_at=i.expires_at,
            accepted_at=i.accepted_at,
            revoked_at=i.revoked_at,
        )
        for i in invites
    ]


@router.delete("/invites/{invite_id}", status_code=204)
def revoke_invite(
    invite_id: uuid.UUID, request: Request, response: Response, admin: AdminDep
) -> Response:
    runtime = _runtime(request)
    try:
        with runtime.store.repository() as repo:
            repo.revoke_invite(AuthInviteId(invite_id), utcnow())
    except UnknownInviteError as exc:
        raise InviteNotFoundProblem() from exc
    audit(
        "admin.invite.revoke",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(invite_id),
    )
    _no_store(response)
    response.status_code = 204
    return response


# --- users -----------------------------------------------------------


@router.get("/users", response_model=list[UserOut])
def list_users(request: Request, response: Response, admin: AdminDep) -> list[UserOut]:
    runtime = _runtime(request)
    with runtime.store.repository() as repo:
        users = repo.list_users()
    _no_store(response)
    return [
        UserOut(
            id=u.id,
            email=u.email,
            display_name=u.display_name,
            role=u.role,
            status=u.status,
            created_at=u.created_at,
            last_login_at=u.last_login_at,
        )
        for u in users
    ]


@router.patch("/users/{user_id}", response_model=UserOut)
def patch_user(
    user_id: uuid.UUID,
    body: UserPatch,
    request: Request,
    response: Response,
    admin: AdminDep,
) -> UserOut:
    _require_recent_mfa(request, admin)
    runtime = _runtime(request)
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
    except UnknownUserError as exc:
        raise UserNotFoundProblem() from exc
    except LastActiveAdminError as exc:
        raise LastAdminProblem() from exc
    audit(
        "admin.user.update",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(uid),
        role=body.role,
        reason=body.status,
    )
    _no_store(response)
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        status=user.status,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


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

    _require_recent_mfa(request, admin)
    runtime = _runtime(request)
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
    _no_store(response)
    return await run_in_threadpool(_deletion_out, runtime, operation)


@router.get("/user-deletions/{operation_id}", response_model=UserDeletionOut)
def get_user_deletion(
    operation_id: str, request: Request, response: Response, admin: AdminDep
) -> UserDeletionOut:
    """Follow an account deletion. Readable AFTER the user and their projects
    are gone — the operation outlives its target by design."""

    runtime = _runtime(request)
    with runtime.store.repository() as repo:
        operation = repo.get_user_deletion(operation_id)
    if operation is None:
        raise NotFoundError(f"no deletion operation {operation_id}")
    _no_store(response)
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

    _require_recent_mfa(request, admin)
    runtime = _runtime(request)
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
    _no_store(response)
    return _deletion_out(runtime, operation)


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


def _assert_no_inflight_transfer(request: Request, user_id: str) -> None:
    """Either direction. A transfer INTO this user would hand them a project
    moments before the account that owns it disappears."""

    plane = getattr(request.app.state, "control_plane", None)
    if plane is None:
        return
    for record in plane.project_config.list_projects():
        active = plane.isolation.active_transfer_for_project(str(record.id))
        if active is None:
            continue
        if user_id in (active.src_owner_id, active.dst_owner_id):
            raise TransferInFlightProblem(active.id)


def _account_deletion_service(request: Request) -> Any:
    return getattr(request.app.state, "account_deletion_service", None)


def _owns_projects(request: Request, owner_id: str) -> bool:
    backend = request.app.state.backend
    return any(
        getattr(record, "owner_id", None) == owner_id
        for record in backend.project_config.list_projects()
    )


# --- ownership transfer (§6.5) ---------------------------------------


@router.post("/projects/{project_id}/transfer", response_model=TransferOut)
def transfer_project(
    project_id: uuid.UUID,
    body: TransferRequest,
    request: Request,
    response: Response,
    admin: AdminDep,
) -> TransferOut:
    """Move a project and its referenced uploads to another account.

    Synchronous by design: the operation is durable and resumable, so a client
    that times out retries with the same ``idempotency_key`` and picks up where
    this left off. A background job would need its own status surface to say
    the same thing.
    """

    _require_recent_mfa(request, admin)
    runtime = _runtime(request)
    dst = AuthUserId(body.dst_owner_id)
    with runtime.store.repository() as repo:
        try:
            destination = repo.get_user(dst)
        except UnknownUserError as exc:
            raise TransferTargetProblem() from exc
        if destination.status != "active":
            raise TransferTargetProblem()

    deployment = request.app.state.deployment
    control = request.app.state.control_plane
    service = OwnershipTransferService(
        backend=request.app.state.backend,
        isolation=control.isolation,
        mirror=control.project_config,
        workflows=control.workflow,
        uploads_dir=deployment.storage.uploads_dir,
    )
    try:
        operation = service.transfer(
            str(project_id),
            dst_owner_id=str(dst),
            idempotency_key=body.idempotency_key,
        )
    except TransferRefused as exc:
        if exc.code == "project_not_found":
            # Reuse the storage error the shared handler already maps to a 404
            # problem document, so an unknown project id reads identically here
            # and on every project route.
            raise UnknownProjectError(str(project_id)) from exc
        raise TransferRefusedProblem(exc.detail) from exc
    _no_store(response)
    return TransferOut(
        operation_id=operation.id,
        project_id=operation.project_id,
        dst_owner_id=operation.dst_owner_id,
        state=operation.state,
    )


# --- access requests (§4.5) ------------------------------------------


class AccessRequestOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    email: str
    note: str | None
    status: str
    created_at: datetime
    handled_at: datetime | None
    invite_id: str | None


class AccessRequestPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AccessRequestOut]
    #: Opaque continuation. Absent when this is the last page.
    next_cursor: str | None = None


class AccessRequestPatch(BaseModel):
    """PATCH, not DELETE. Dismissing is a decision worth keeping: it is what
    stops the same address cycling back through the queue unexplained, and it
    is what an administrator looks at when the person emails to ask."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["dismissed"]


class AccessRequestInvited(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: str
    invite_id: str
    #: **Manual delivery for now.** Until the mail seam ships, converting a
    #: request hands the administrator a URL to send themselves. Declared here
    #: so the UI is not built against a `delivery` field that does not exist.
    invite_url: str
    #: What actually happened. `manual` means nothing was sent and the URL is
    #: the administrator's to pass on; `failed` means the invite EXISTS and
    #: delivery did not — the URL is still usable, so this is not an error.
    delivery: DeliveryOutcome
    expires_at: datetime


@router.get("/access-requests", response_model=AccessRequestPage)
def list_access_requests(
    request: Request,
    response: Response,
    admin: AdminDep,
    status_filter: Annotated[
        Literal["pending", "invited", "dismissed"] | None, Query(alias="status")
    ] = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=_MAX_ACCESS_REQUEST_PAGE)] = 50,
) -> AccessRequestPage:
    """The queue, oldest first. Keyset-paged on ``(created_at, id)`` — an
    offset cursor would skip or repeat rows as the queue is worked through."""

    runtime = _runtime(request)
    after = _decode_access_cursor(cursor)
    with runtime.store.repository() as repo:
        # One extra row answers "is there a next page" without a second query.
        rows = repo.list_access_requests(
            status=status_filter, after=after, limit=limit + 1
        )
    has_more = len(rows) > limit
    rows = rows[:limit]
    _no_store(response)
    return AccessRequestPage(
        items=[
            AccessRequestOut(
                id=row.id,
                email=row.email_normalized,
                note=row.note,
                status=row.status,
                created_at=row.created_at,
                handled_at=row.handled_at,
                invite_id=None if row.invite_id is None else str(row.invite_id),
            )
            for row in rows
        ],
        next_cursor=(_encode_access_cursor(rows[-1]) if has_more and rows else None),
    )


@router.post(
    "/access-requests/{request_id}/invite",
    status_code=201,
    response_model=AccessRequestInvited,
)
def convert_access_request(
    request_id: str, request: Request, response: Response, admin: AdminDep
) -> AccessRequestInvited:
    """Turn a pending request into an invite, in ONE transaction.

    Both rows live in ``auth.sqlite``, so this is genuinely atomic: there is no
    state where the invite exists and the request still reads as pending, which
    would show the address twice in the queue and invite a second invite.

    The transition is a conditional UPDATE on ``status = 'pending'``, so two
    administrators acting at once resolve by row count — the loser is told,
    rather than silently creating a duplicate invite.
    """

    _require_recent_mfa(request, admin)
    runtime = _runtime(request)
    now = utcnow()
    raw = new_token()
    try:
        with runtime.store.repository() as repo, repo.transaction():
            pending = repo.get_access_request(request_id)
            if pending is None:
                raise NotFoundError(f"no access request {request_id}")
            if pending.status != "pending":
                raise AccessRequestNotPendingProblem(pending.status)
            if not _domain_allowed(runtime, pending.email_normalized):
                raise DomainNotAllowedProblem()
            invite = repo.create_invite(
                invite_id=AuthInviteId(uuid.uuid4()),
                email_normalized=pending.email_normalized,
                token_hash=hash_token(raw),
                role="member",
                purpose="invite",
                invited_by=admin.user.id,
                created_at=now,
                expires_at=now + timedelta(seconds=runtime.settings.invite_ttl_s),
            )
            if not repo.handle_access_request(
                request_id,
                status="invited",
                handled_by=admin.user.id,
                at=now,
                invite_id=invite.id,
            ):
                # Someone else won the race between the read and this update.
                raise AccessRequestNotPendingProblem("invited")
    except DuplicatePendingInviteError as exc:
        raise PendingInviteProblem() from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc
    audit(
        "admin.access_request.invite",
        request=request,
        actor_id=str(admin.user.id),
        target_id=request_id,
        target_email=pending.email_normalized,
    )
    invite_url = _invite_url(request, raw)
    delivery = _deliver_invite(
        runtime,
        request,
        pending.email_normalized,
        invite_url,
        "invite",
        invite.expires_at,
    )
    _no_store(response)
    return AccessRequestInvited(
        request_id=request_id,
        invite_id=str(invite.id),
        invite_url=invite_url,
        expires_at=invite.expires_at,
        delivery=delivery,
    )


@router.patch("/access-requests/{request_id}", response_model=AccessRequestOut)
def update_access_request(
    request_id: str,
    body: AccessRequestPatch,
    request: Request,
    response: Response,
    admin: AdminDep,
) -> AccessRequestOut:
    """Dismiss a request. PATCH rather than DELETE: the decision is the record."""

    runtime = _runtime(request)
    now = utcnow()
    with runtime.store.repository() as repo:
        if repo.get_access_request(request_id) is None:
            raise NotFoundError(f"no access request {request_id}")
        if not repo.handle_access_request(
            request_id, status=body.status, handled_by=admin.user.id, at=now
        ):
            raise AccessRequestNotPendingProblem("already handled")
        updated = repo.get_access_request(request_id)
    assert updated is not None  # noqa: S101 - just written in this transaction
    audit(
        "admin.access_request.dismiss",
        request=request,
        actor_id=str(admin.user.id),
        target_id=request_id,
    )
    _no_store(response)
    return AccessRequestOut(
        id=updated.id,
        email=updated.email_normalized,
        note=updated.note,
        status=updated.status,
        created_at=updated.created_at,
        handled_at=updated.handled_at,
        invite_id=None if updated.invite_id is None else str(updated.invite_id),
    )
