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

import uuid
from datetime import datetime

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr

from ghsci.api.auth_dependencies import (
    AdminDep,
    AuthRuntime,
    Identity,
    get_auth_runtime,
)
from ghsci.api.auth_errors import NO_STORE, AuthUnavailableProblem
from ghsci.api.errors import ProblemError
from ghsci.api.transfer_service import OwnershipTransferService, TransferRefused
from ghsci.auth.audit import audit
from ghsci.auth.emails import normalize_email
from ghsci.auth.linking import domain_allowed
from ghsci.auth.passwords import hash_token, new_token
from ghsci.auth.sessions import utcnow
from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import (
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
    invite_url: str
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
    _no_store(response)
    return InviteCreated(
        id=invite.id,
        invite_url=_invite_url(request, raw),
        expires_at=invite.expires_at,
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


@router.delete("/users/{user_id}", status_code=204)
def delete_user(
    user_id: uuid.UUID, request: Request, response: Response, admin: AdminDep
) -> Response:
    _require_recent_mfa(request, admin)
    runtime = _runtime(request)
    uid = AuthUserId(user_id)
    # Different files, no FK: a user row vanishing while projects still name it
    # leaves them unreachable (§5.1). Refuse while they own any.
    if _owns_projects(request, str(uid)):
        raise OwnsProjectsProblem()
    try:
        with runtime.store.repository() as repo:
            repo.delete_user(uid)
    except UnknownUserError as exc:
        raise UserNotFoundProblem() from exc
    except LastActiveAdminError as exc:
        raise LastAdminProblem() from exc
    audit(
        "admin.user.delete",
        request=request,
        actor_id=str(admin.user.id),
        target_id=str(uid),
    )
    _no_store(response)
    response.status_code = 204
    return response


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
