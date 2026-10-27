"""``/api/v1/auth/me`` — the signed-in user's own data: a copy, or erasure.

Two data-subject rights the account exercises itself, without writing to an
administrator (21_MULTI_USER.md §9.4):

- ``GET /me/export`` — what the app holds about the caller, as one JSON file:
  the account record, sessions (metadata only), sign-in providers, access
  requests and invitations, and a list of their projects and uploads (names,
  sizes and dates, not the files). Nothing secret, hashed or tokenised
  crosses: the DTOs below have no field to put one in.
- ``DELETE /me`` — closing the account. Not a second deletion path: the same
  ``freeze_account`` the administrator's ``DELETE /admin/users/{id}`` calls,
  so the account's projects, their data and its uploads go with it on the
  same durable ledger, and the same refusals apply (the last active
  administrator, a transfer in flight). ``GET /me/deletion`` says beforehand
  what that would take and which re-authentication it will ask for.

Security events are not part of the export: they are lines in the system
journal (``ghsci.auth.audit``), which this process does not read. The file
says so rather than passing for complete.

Async handlers, because the DuckDB reads go through the gate and the freeze
holds the exclusive lease; every identity-store call and every Argon2 verify
runs in the threadpool (``test_no_sync_db_on_loop``).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ghsci.api.auth_dependencies import AuthRuntime, CurrentUserDep, Identity
from ghsci.api.auth_errors import (
    NO_STORE,
    RecentMfaRequiredProblem,
    RecentSignInRequiredProblem,
    translate_auth_errors,
)
from ghsci.api.dependencies import exclusive_maintenance_endpoint
from ghsci.api.middleware.ratelimit import report_quota
from ghsci.api.openapi import problem_responses, rate_limited
from ghsci.api.routes.admin.users import (
    ConfirmationMismatchProblem,
    UserDeletionOut,
    deletion_out,
    freeze_account,
)
from ghsci.api.routes.auth import apply_cookie, client_ip, runtime_or_503
from ghsci.auth.audit import audit
from ghsci.auth.cookies import clear_session_cookie
from ghsci.auth.emails import normalize_email
from ghsci.auth.errors import InvalidCredentialsError
from ghsci.auth.sessions import utcnow
from ghsci.storage.interfaces.identity import AccessRequest, AuthInvite, AuthUser

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

#: Which re-authentication closing the account asks for. An administrator
#: re-verifies their authenticator, like every other sensitive administration
#: (§4.9); an account with a password types it, like a password change; an
#: account that signs in only with Google or GitHub has neither, and signs in
#: again.
Reauthentication = Literal["authenticator", "password", "sign_in"]


# --- wire models -----------------------------------------------------


class ExportAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    email_verified: bool
    display_name: str | None
    role: str
    status: str
    ui_language: str | None
    created_at: datetime
    last_login_at: datetime | None
    password_changed_at: datetime | None
    #: ``password`` and/or the providers linked — never the credential.
    sign_in_methods: list[str]
    totp_enrolled_at: datetime | None
    totp_confirmed_at: datetime | None
    #: How many remain, not what they are.
    recovery_codes_unused: int


class ExportSession(BaseModel):
    """One sign-in. The session's id, and the keyed hashes of the address and
    browser it came from, stay in the store: each is a credential or derived
    from one, and none tells the reader anything."""

    model_config = ConfigDict(extra="forbid")

    state: str
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    absolute_expires_at: datetime
    mfa_verified_at: datetime | None
    revoked_at: datetime | None
    #: The session this download was made with.
    current: bool


class ExportOAuthLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    #: The provider's own id for the account — what links it, not a secret.
    provider_account_id: str
    email_at_link: str
    linked_at: datetime


class ExportAccessToken(BaseModel):
    """A personal access token, by what its list shows: never its secret, its
    keyed hash or the public id inside it."""

    model_config = ConfigDict(extra="forbid")

    name: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class ExportAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    note: str | None
    status: str
    created_at: datetime
    handled_at: datetime | None


class ExportInvite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    role: str
    purpose: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    delivery_state: str


class ExportProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    codename: str
    name: str
    created_at: datetime
    #: Bytes its database and artifacts take on this server's disk; null when
    #: not measured here. The files themselves are not in the export.
    size_on_disk_bytes: int | None


class ExportUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Relative to the account's upload folder.
    name: str
    size_bytes: int
    modified_at: datetime


class ExportAuditLog(BaseModel):
    """Where the security events about the account are, since they are not here."""

    model_config = ConfigDict(extra="forbid")

    included: Literal[False] = False
    held_in: Literal["system_journal"] = "system_journal"
    #: What the operator states the host keeps logs for; null when unstated.
    retention_days: int | None
    note: str = (
        "Sign-ins, invitations and changes to accounts are recorded in the "
        "server's system log, which this file does not include. Ask the "
        "operator of this deployment for them."
    )


class DataExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["ghsci-account-export"] = "ghsci-account-export"
    version: Literal[1] = 1
    generated_at: datetime
    account: ExportAccount
    sessions: list[ExportSession]
    oauth_links: list[ExportOAuthLink]
    access_tokens: list[ExportAccessToken]
    access_requests: list[ExportAccessRequest]
    invites_sent: list[ExportInvite]
    invites_received: list[ExportInvite]
    projects: list[ExportProject]
    #: Null when this server has no upload folder configured.
    uploads: list[ExportUpload] | None
    audit_log: ExportAuditLog


class AccountDeletionPreview(BaseModel):
    """What closing the account would take, so the confirmation can say it."""

    model_config = ConfigDict(extra="forbid")

    #: Projects deleted with the account, with their data and reports.
    projects: int
    reauthentication: Reauthentication
    #: Whether that re-authentication is already fresh. Always false for a
    #: password, which is asked for every time.
    reauthenticated: bool
    #: The only active administrator cannot close their account.
    last_admin: bool
    #: How long backups may keep a copy (the operator's statement); null when
    #: unstated.
    backup_retention_days: int | None


class AccountDeleteBody(BaseModel):
    """Typed confirmation — the account's own address, because this has no
    undo — and the current password, for an account that has one."""

    model_config = ConfigDict(extra="forbid")

    confirm_email: str
    current_password: str | None = None


# --- reads -----------------------------------------------------------


def _deployment(request: Request) -> Any:
    return getattr(request.app.state, "deployment", None)


async def _owned_projects(request: Request, owner_id: str) -> list[Any]:
    """The AUTHORITATIVE set, owner-scoped in storage (§5.1), through the gate
    like every other DuckDB read."""

    backend = request.app.state.backend

    def _list() -> list[Any]:
        return list(backend.project_config.list_projects_for_owner(owner_id))

    projects: list[Any] = await request.app.state.db_gate.run(
        _list, label="account:projects"
    )
    return projects


def _project_sizes(deployment: Any, projects: list[Any]) -> dict[str, int | None]:
    if deployment is None:
        return {str(project.id): None for project in projects}

    from ghsci.api.maintenance_service import dir_size
    from ghsci.storage.project_lifecycle import ProjectLifecycle

    lifecycle = ProjectLifecycle(deployment)
    return {
        str(project.id): dir_size(lifecycle.project_dir(project.id))
        + dir_size(lifecycle.artifacts_dir(project.id))
        for project in projects
    }


def _uploads(deployment: Any, owner_id: str) -> list[ExportUpload] | None:
    """The files under the account's own upload root, never the flat legacy
    one, and never through a symlink."""

    if deployment is None or deployment.storage.uploads_dir is None:
        return None

    from ghsci.uploads import user_uploads_root

    root = user_uploads_root(deployment.storage.uploads_dir, owner_id)
    if not root.is_dir():
        return []
    files: list[ExportUpload] = []
    for path in sorted(root.rglob("*")):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
        except OSError:
            continue
        files.append(
            ExportUpload(
                name=Path(path).relative_to(root).as_posix(),
                size_bytes=stat.st_size,
                modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
            )
        )
    return files


def _invite(invite: AuthInvite) -> ExportInvite:
    return ExportInvite(
        email=invite.email_normalized,
        role=invite.role,
        purpose=invite.purpose,
        created_at=invite.created_at,
        expires_at=invite.expires_at,
        accepted_at=invite.accepted_at,
        revoked_at=invite.revoked_at,
        delivery_state=invite.delivery_state,
    )


def _access_request(row: AccessRequest) -> ExportAccessRequest:
    return ExportAccessRequest(
        email=row.email,
        note=row.note,
        status=row.status,
        created_at=row.created_at,
        handled_at=row.handled_at,
    )


def _identity_export(
    runtime: AuthRuntime, identity: Identity, now: datetime
) -> dict[str, Any]:
    """Charge the limiter, then read everything the identity store holds about
    the caller in one checkout. Charged first, so a refused request reads
    nothing."""

    user_id = identity.user.id
    with translate_auth_errors():
        runtime.limiter_data_export.record(str(user_id), now)
        runtime.limiter_data_export_global.record("*", now)
        with runtime.store.repository() as repo:
            user = repo.get_user(user_id)
            sessions = repo.list_sessions_for_user(user_id)
            links = repo.list_oauth_accounts_for_user(user_id)
            tokens = repo.list_access_tokens(user_id, include_revoked=True)
            credential = repo.get_totp_credential(user_id)
            unused_codes = repo.count_unused_recovery_codes(user_id)
            requests = repo.list_access_requests_for_email(user.email_normalized)
            sent = repo.list_invites_issued_by(user_id)
            received = repo.list_invites_for_email(user.email_normalized)
    methods = (["password"] if user.password_hash is not None else []) + sorted(
        {link.provider for link in links}
    )
    return {
        "account": ExportAccount(
            id=user.id,
            email=user.email,
            email_verified=user.email_verified,
            display_name=user.display_name,
            role=user.role,
            status=user.status,
            ui_language=user.ui_language,
            created_at=user.created_at,
            last_login_at=user.last_login_at,
            password_changed_at=user.password_changed_at,
            sign_in_methods=methods,
            totp_enrolled_at=None if credential is None else credential.created_at,
            totp_confirmed_at=None if credential is None else credential.confirmed_at,
            recovery_codes_unused=unused_codes,
        ),
        "sessions": [
            ExportSession(
                state=session.state,
                created_at=session.created_at,
                last_used_at=session.last_used_at,
                expires_at=session.expires_at,
                absolute_expires_at=session.absolute_expires_at,
                mfa_verified_at=session.mfa_verified_at,
                revoked_at=session.revoked_at,
                current=session.id_hash == identity.session.id_hash,
            )
            for session in sessions
        ],
        "oauth_links": [
            ExportOAuthLink(
                provider=link.provider,
                provider_account_id=link.provider_account_id,
                email_at_link=link.email_at_link,
                linked_at=link.linked_at,
            )
            for link in links
        ],
        "access_tokens": [
            ExportAccessToken(
                name=token.name,
                scopes=list(token.scopes),
                created_at=token.created_at,
                expires_at=token.expires_at,
                last_used_at=token.last_used_at,
                revoked_at=token.revoked_at,
            )
            for token in tokens
        ],
        "access_requests": [_access_request(row) for row in requests],
        "invites_sent": [_invite(invite) for invite in sent],
        "invites_received": [_invite(invite) for invite in received],
    }


@router.get("/me/export", response_model=DataExport, responses=rate_limited())
async def export_my_data(request: Request, identity: CurrentUserDep) -> Response:
    """A copy of what the app holds about the caller, as a JSON download.

    Rate limited per account and in all (``data_export_max_*``): each export
    walks the account's directories to size them. Audited, like the
    administrator's export — a file of personal data is leaving the server.
    """

    runtime = runtime_or_503(request)
    now = utcnow()
    owner_id = str(identity.user.id)
    report_quota(request, "data-export", runtime.limiter_data_export, owner_id)
    report_quota(
        request,
        "data-export-all",
        runtime.limiter_data_export_global,
        "*",
        shared=True,
    )
    held = await run_in_threadpool(_identity_export, runtime, identity, now)
    projects = await _owned_projects(request, owner_id)
    deployment = _deployment(request)
    sizes = await run_in_threadpool(_project_sizes, deployment, projects)
    uploads = await run_in_threadpool(_uploads, deployment, owner_id)
    privacy = deployment.privacy if deployment is not None else None
    export = DataExport(
        generated_at=now,
        projects=[
            ExportProject(
                id=str(project.id),
                codename=project.codename,
                name=project.name,
                created_at=project.created_at,
                size_on_disk_bytes=sizes[str(project.id)],
            )
            for project in projects
        ],
        uploads=uploads,
        audit_log=ExportAuditLog(
            retention_days=None if privacy is None else privacy.log_retention_days
        ),
        **held,
    )
    audit("auth.account.export", request=request, actor_id=owner_id)
    return Response(
        content=export.model_dump_json(indent=2),
        media_type="application/json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="ghsci-my-data-{now.strftime("%Y%m%d")}.json"'
            ),
            # A directly-returned Response does not pick up the injected
            # response's headers the way a model return does.
            "Cache-Control": NO_STORE,
        },
    )


# --- closing the account ---------------------------------------------


def _reauthentication_for(user: AuthUser) -> Reauthentication:
    if user.role == "admin":
        return "authenticator"
    if user.password_hash is not None:
        return "password"
    return "sign_in"


def _preview(runtime: AuthRuntime, identity: Identity) -> dict[str, Any]:
    user = identity.user
    now = utcnow()
    kind = _reauthentication_for(user)
    fresh = {
        "authenticator": runtime.sessions.has_recent_mfa(identity.session, now=now),
        "password": False,
        "sign_in": runtime.sessions.has_recent_sign_in(identity.session, now=now),
    }[kind]
    with runtime.store.repository() as repo:
        last_admin = user.role == "admin" and repo.count_active_admins() <= 1
    return {
        "reauthentication": kind,
        "reauthenticated": fresh,
        "last_admin": last_admin,
    }


@router.get("/me/deletion", response_model=AccountDeletionPreview)
async def preview_my_deletion(
    request: Request, response: Response, identity: CurrentUserDep
) -> AccountDeletionPreview:
    """What ``DELETE /me`` would take, and what it will ask for."""

    runtime = runtime_or_503(request)
    preview = await run_in_threadpool(_preview, runtime, identity)
    projects = await _owned_projects(request, str(identity.user.id))
    deployment = _deployment(request)
    response.headers["Cache-Control"] = NO_STORE
    return AccountDeletionPreview(
        projects=len(projects),
        backup_retention_days=(
            None if deployment is None else deployment.privacy.backup_retention_days
        ),
        **preview,
    )


def _reauthenticate(
    runtime: AuthRuntime,
    identity: Identity,
    current_password: str | None,
    request: Request,
) -> None:
    """The account proves it is still its owner at the keyboard.

    A password is verified behind the same failure buckets as a login: this is
    a password oracle like any other, and the reservation precedes the Argon2
    work (§4.8).
    """

    user = identity.user
    now = utcnow()
    kind = _reauthentication_for(user)
    if kind == "authenticator":
        if not runtime.sessions.has_recent_mfa(identity.session, now=now):
            raise RecentMfaRequiredProblem()
        return
    if kind == "sign_in":
        if not runtime.sessions.has_recent_sign_in(identity.session, now=now):
            raise RecentSignInRequiredProblem()
        return
    assert user.password_hash is not None
    email = user.email_normalized
    source = client_ip(request)
    with translate_auth_errors():
        runtime.limiter_account.reserve(email, now)
        runtime.limiter_source.reserve(source, now)
        if current_password is None or not runtime.passwords.verify(
            user.password_hash, current_password
        ):
            runtime.limiter_account.record_failure(email, now)
            runtime.limiter_source.record_failure(source, now)
            audit(
                "auth.account.delete",
                outcome="failure",
                request=request,
                actor_id=str(user.id),
            )
            raise InvalidCredentialsError()
        runtime.limiter_account.record_success(email)


@router.delete(
    "/me",
    status_code=202,
    response_model=UserDeletionOut,
    # The last administrator and a transfer in flight; the sign-in buckets a
    # wrong password charges.
    responses=problem_responses(409, 429),
)
@exclusive_maintenance_endpoint
async def delete_my_account(
    body: AccountDeleteBody,
    request: Request,
    response: Response,
    identity: CurrentUserDep,
) -> UserDeletionOut:
    """Close the caller's own account and everything it owns. **202, and
    uncancellable.**

    The freeze happens before this returns — every session revoked (this one
    included, so the cookie is cleared too), live invitations to the address
    revoked, the account disabled — and the projects, their data and the
    uploads are deleted after it on the durable ledger an administrator can
    follow and resume. Backups are not touched: copies in them expire on the
    backup schedule.

    ``400`` when the typed address is not the account's; ``401`` for a wrong
    password; ``403`` when the authenticator verification or the sign-in is
    too old; ``409`` for the last active administrator and for a transfer in
    flight.
    """

    runtime = runtime_or_503(request)
    user = identity.user
    if normalize_email(body.confirm_email) != user.email_normalized:
        raise ConfirmationMismatchProblem()
    await run_in_threadpool(
        _reauthenticate, runtime, identity, body.current_password, request
    )
    operation = await freeze_account(request, user, actor_id=user.id)
    audit(
        "auth.account.delete",
        request=request,
        actor_id=str(user.id),
        target_id=str(user.id),
        operation_id=operation.id,
    )
    apply_cookie(response, clear_session_cookie(runtime.settings))
    response.headers["Cache-Control"] = NO_STORE
    return await run_in_threadpool(deletion_out, runtime, operation)


__all__ = ["router"]
