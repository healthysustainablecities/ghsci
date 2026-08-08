"""``/api/v1/auth`` — login, logout, me, invites, password, TOTP (§9.4).

Every handler is a plain ``def`` (Argon2 and SQLite must stay off the event
loop — the house precedent is ``routes/workflow.py``) and every sensitive
response carries ``Cache-Control: no-store`` (§4.9). Failures are the
generic problems from ``api/auth_errors.py``: unknown email, wrong
password, disabled account and bad TOTP code are byte-identical 401s, and
the invite probe answers one 404 shape whatever the reason (§4.5/§4.8).

Rate-limit reservations happen **before** any Argon2 work, and unknown-email
paths burn a dummy verify through the same semaphore, so the timing and the
bucket cost are the same whether or not the account exists.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr

from ghsci.api.auth_dependencies import (
    AuthRuntime,
    CurrentUserDep,
    Identity,
    IdentityAnyDep,
    OptionalIdentityDep,
    PendingIdentityDep,
    get_auth_runtime,
)
from ghsci.api.auth_errors import (
    NO_STORE,
    AuthUnavailableProblem,
    InvalidInviteAcceptProblem,
    InvalidInviteProblem,
    TotpAlreadyEnrolledProblem,
    translate_auth_errors,
)
from ghsci.auth.cookies import (
    CookieSpec,
    clear_invite_flow_cookie,
    clear_session_cookie,
    invite_flow_cookie,
    session_cookie,
)
from ghsci.auth.errors import InvalidCredentialsError
from ghsci.auth.passwords import hash_token, new_token, validate_new_password
from ghsci.auth.sessions import utcnow
from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import (
    AuthInvite,
    AuthUser,
    IdentityRepository,
    InviteFlow,
    SessionState,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


# --- wire models -----------------------------------------------------


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str


class UserOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    email: str
    display_name: str | None
    role: str
    mfa_required: bool = False


class ProbeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str


class ProbeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str
    role: str
    expires_at: datetime
    existing_account: bool


class AcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str
    password: str


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str | None = None
    new_password: str


class TotpEnrollResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provisioning_uri: str
    recovery_codes: list[str]


class TotpVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = None
    recovery_code: str | None = None


# --- helpers ---------------------------------------------------------


def _normalize_email(email: str) -> str:
    """§7: EmailStr validation (done by pydantic) then strip().lower() on the
    whole string — deliberately no plus-address folding or dot-stripping."""

    return email.strip().lower()


def _runtime_or_503(request: Request) -> AuthRuntime:
    runtime = get_auth_runtime(request)
    if runtime is None:
        raise AuthUnavailableProblem()
    return runtime


def _apply_cookie(response: Response, spec: CookieSpec) -> None:
    response.set_cookie(
        key=spec.key,
        value=spec.value,
        max_age=spec.max_age,
        secure=spec.secure,
        httponly=spec.httponly,
        samesite=spec.samesite,
        path=spec.path,
    )


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = NO_STORE


def _client_ip(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _session_state_for(user: AuthUser) -> SessionState:
    """§4.9: EVERY admin primary authentication yields ``pending_mfa`` —
    TOTP verification is what completes an admin login."""

    return "pending_mfa" if user.role == "admin" else "active"


def _session_max_age(runtime: AuthRuntime, user: AuthUser) -> int:
    settings = runtime.settings
    if user.role == "admin":
        return settings.admin_session_absolute_ttl_s
    return settings.session_absolute_ttl_s


def _user_out(user: AuthUser, *, mfa_required: bool) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        mfa_required=mfa_required,
    )


def _live_invite(invite: AuthInvite | None, now: datetime) -> AuthInvite:
    if (
        invite is None
        or invite.accepted_at is not None
        or invite.revoked_at is not None
        or invite.expires_at <= now
    ):
        raise InvalidInviteProblem()
    return invite


def _establish_session(
    runtime: AuthRuntime,
    repo: IdentityRepository,
    response: Response,
    user: AuthUser,
    *,
    old: Identity | None,
    now: datetime,
    request: Request,
    state: SessionState,
    mfa_verified_at: datetime | None = None,
) -> None:
    raw = runtime.sessions.rotate(
        repo,
        old.session if old is not None else None,
        user,
        state=state,
        now=now,
        client_ip=_client_ip(request),
        user_agent=request.headers.get("user-agent"),
        mfa_verified_at=mfa_verified_at,
    )
    _apply_cookie(
        response,
        session_cookie(
            runtime.settings, raw, max_age_s=_session_max_age(runtime, user)
        ),
    )


# --- routes ----------------------------------------------------------


@router.post("/login", response_model=UserOut)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    identity: OptionalIdentityDep,
) -> UserOut:
    runtime = _runtime_or_503(request)
    now = utcnow()
    email = _normalize_email(body.email)
    source = _client_ip(request)
    with translate_auth_errors():
        runtime.limiter_account.reserve(email, now)
        runtime.limiter_source.reserve(source, now)
        with runtime.store.repository() as repo:
            user = repo.get_user_by_email(email)
            usable = (
                user is not None
                and user.status == "active"
                and user.password_hash is not None
            )
            if not usable:
                runtime.passwords.dummy_verify()
                runtime.limiter_account.record_failure(email, now)
                runtime.limiter_source.record_failure(source, now)
                raise InvalidCredentialsError()
            assert user is not None and user.password_hash is not None
            if not runtime.passwords.verify(user.password_hash, body.password):
                runtime.limiter_account.record_failure(email, now)
                runtime.limiter_source.record_failure(source, now)
                raise InvalidCredentialsError()
            runtime.limiter_account.record_success(email)
            if runtime.passwords.needs_rehash(user.password_hash):
                repo.set_password(
                    user.id, runtime.passwords.hash(body.password), changed_at=now
                )
            repo.record_login(user.id, now)
            state = _session_state_for(user)
            _establish_session(
                runtime,
                repo,
                response,
                user,
                old=identity,
                now=now,
                request=request,
                state=state,
            )
    _no_store(response)
    return _user_out(user, mfa_required=state == "pending_mfa")


@router.post("/logout", status_code=204)
def logout(
    request: Request, response: Response, identity: OptionalIdentityDep
) -> Response:
    """Idempotent (§9.4): no valid session still answers 204 + a cleared
    cookie."""

    runtime = get_auth_runtime(request)
    if runtime is not None and identity is not None:
        with runtime.store.repository() as repo:
            runtime.sessions.revoke(repo, identity.raw_token, now=utcnow())
    if runtime is not None:
        _apply_cookie(response, clear_session_cookie(runtime.settings))
    _no_store(response)
    response.status_code = 204
    return response


@router.get("/me", response_model=UserOut)
def me(request: Request, response: Response, identity: IdentityAnyDep) -> UserOut:
    """The SPA's session probe — cheap, 401-never-redirect, and accepts a
    ``pending_mfa`` session so a refresh mid-challenge can resume (§9.4)."""

    _no_store(response)
    return _user_out(
        identity.user, mfa_required=identity.session.state == "pending_mfa"
    )


@router.post("/invites/probe", response_model=ProbeResponse)
def probe_invite(
    body: ProbeRequest, request: Request, response: Response
) -> ProbeResponse:
    """Validate a token (arriving from the URL fragment via POST — §4.5) and
    set the one-time invite-flow cookie that later carries the association
    into an OAuth start without a token in any URL."""

    runtime = _runtime_or_503(request)
    now = utcnow()
    with translate_auth_errors():
        runtime.limiter_source.reserve(_client_ip(request), now)
        with runtime.store.repository() as repo:
            invite = _live_invite(
                repo.get_invite_by_token_hash(hash_token(body.token)), now
            )
            existing = repo.get_user_by_email(invite.email_normalized) is not None
            raw_flow = new_token()
            repo.create_invite_flow(
                InviteFlow(
                    id=str(uuid.uuid4()),
                    invite_id=invite.id,
                    flow_hmac=runtime.sessions.fingerprint(raw_flow) or "",
                    created_at=now,
                    expires_at=now + timedelta(minutes=10),
                )
            )
    _apply_cookie(response, invite_flow_cookie(runtime.settings, raw_flow))
    _no_store(response)
    return ProbeResponse(
        email=invite.email_normalized,
        role=invite.role,
        expires_at=invite.expires_at,
        existing_account=existing,
    )


@router.post("/invites/accept", response_model=UserOut)
def accept_invite(
    body: AcceptRequest,
    request: Request,
    response: Response,
    identity: OptionalIdentityDep,
) -> UserOut:
    """Create the account — or, for an existing account, reset its password
    (§4.5 recovery) — then establish a session. One transaction; the invite
    can be redeemed exactly once."""

    runtime = _runtime_or_503(request)
    now = utcnow()
    with translate_auth_errors():
        runtime.limiter_source.reserve(_client_ip(request), now)
        password = validate_new_password(body.password)
        password_hash = runtime.passwords.hash(password)
        with runtime.store.repository() as repo:
            with repo.transaction():
                invite = repo.get_invite_by_token_hash(hash_token(body.token))
                try:
                    live = _live_invite(invite, now)
                except InvalidInviteProblem as exc:
                    raise InvalidInviteAcceptProblem() from exc
                existing = repo.get_user_by_email(live.email_normalized)
                if existing is None:
                    user = repo.create_user(
                        user_id=AuthUserId(uuid.uuid4()),
                        email=live.email_normalized,
                        email_normalized=live.email_normalized,
                        # The admin vouched for the address and possession of
                        # the token proves delivery (§4.6).
                        email_verified=True,
                        display_name=None,
                        password_hash=password_hash,
                        role=live.role,
                        created_at=now,
                    )
                else:
                    # Recovery path: the invite's role is IGNORED for an
                    # existing account (§4.5) — role changes go through the
                    # admin surface, never a token a user redeems.
                    user = existing
                    repo.set_password(user.id, password_hash, changed_at=now)
                    repo.revoke_sessions_for_user(user.id, now)
                if not repo.redeem_invite(live.id, accepted_user_id=user.id, at=now):
                    raise InvalidInviteAcceptProblem()
                repo.record_login(user.id, now)
                state = _session_state_for(user)
                _establish_session(
                    runtime,
                    repo,
                    response,
                    user,
                    old=identity,
                    now=now,
                    request=request,
                    state=state,
                )
    _apply_cookie(response, clear_invite_flow_cookie(runtime.settings))
    _no_store(response)
    return _user_out(user, mfa_required=state == "pending_mfa")


@router.post("/password", status_code=204)
def change_password(
    body: PasswordChangeRequest,
    request: Request,
    response: Response,
    identity_any: CurrentUserDep,
) -> Response:
    """Active session only; rotates it and revokes every other one (§9.4).
    ``current_password`` is required iff a hash exists — an OAuth-only user
    sets their first password without one."""

    runtime = _runtime_or_503(request)
    now = utcnow()
    with translate_auth_errors():
        user = identity_any.user
        if user.password_hash is not None:
            if body.current_password is None or not runtime.passwords.verify(
                user.password_hash, body.current_password
            ):
                raise InvalidCredentialsError()
        password = validate_new_password(body.new_password)
        new_hash = runtime.passwords.hash(password)
        with runtime.store.repository() as repo:
            with repo.transaction():
                repo.set_password(user.id, new_hash, changed_at=now)
                repo.revoke_sessions_for_user(user.id, now)
                _establish_session(
                    runtime,
                    repo,
                    response,
                    user,
                    old=identity_any,
                    now=now,
                    request=request,
                    state="active",
                    mfa_verified_at=identity_any.session.mfa_verified_at,
                )
    _no_store(response)
    response.status_code = 204
    return response


@router.post("/totp/enroll", response_model=TotpEnrollResponse)
def totp_enroll(
    request: Request, response: Response, identity: PendingIdentityDep
) -> TotpEnrollResponse:
    """Provisioning URI + recovery codes, exactly once, ``no-store`` (§4.9).
    Re-enrolling before confirmation replaces the secret (fresh QR); after
    confirmation it is a 409 — recovery is an admin re-invite."""

    runtime = _runtime_or_503(request)
    with translate_auth_errors():
        with runtime.store.repository() as repo:
            if runtime.totp.is_confirmed(repo, identity.user.id):
                raise TotpAlreadyEnrolledProblem()
            material = runtime.totp.enroll(
                repo, identity.user.id, identity.user.email, now=utcnow()
            )
    _no_store(response)
    return TotpEnrollResponse(
        provisioning_uri=material.provisioning_uri,
        recovery_codes=material.recovery_codes,
    )


@router.post("/totp/verify", response_model=UserOut)
def totp_verify(
    body: TotpVerifyRequest,
    request: Request,
    response: Response,
    identity: PendingIdentityDep,
) -> UserOut:
    """Complete an admin login (``pending_mfa`` → rotated active session), or
    refresh the recent-MFA window on an already-active session (§4.9)."""

    runtime = _runtime_or_503(request)
    now = utcnow()
    source = _client_ip(request)
    with translate_auth_errors():
        runtime.limiter_source.reserve(source, now)
        runtime.limiter_account.reserve(identity.user.email_normalized, now)
        with runtime.store.repository() as repo:
            pending = identity.session.state == "pending_mfa"
            verified = False
            if body.code is not None:
                verified = runtime.totp.verify_code(
                    repo, identity.user.id, body.code, now=now, confirm=pending
                )
            elif body.recovery_code is not None:
                verified = runtime.totp.redeem_recovery_code(
                    repo, identity.user.id, body.recovery_code, now=now
                )
            if not verified:
                runtime.limiter_account.record_failure(
                    identity.user.email_normalized, now
                )
                runtime.limiter_source.record_failure(source, now)
                raise InvalidCredentialsError()
            runtime.limiter_account.record_success(identity.user.email_normalized)
            if pending:
                _establish_session(
                    runtime,
                    repo,
                    response,
                    identity.user,
                    old=identity,
                    now=now,
                    request=request,
                    state="active",
                    mfa_verified_at=now,
                )
            else:
                repo.record_mfa_verified(identity.session.id_hash, now)
    _no_store(response)
    return _user_out(identity.user, mfa_required=False)
