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

import dataclasses
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from ghsci.api.auth_dependencies import (
    AuthRuntime,
    CurrentUserDep,
    Identity,
    IdentityAnyDep,
    OptionalIdentityDep,
    PendingIdentityDep,
    client_address,
    client_source,
    get_auth_runtime,
    require_auth_runtime,
)
from ghsci.api.auth_errors import (
    NO_STORE,
    AuthUnavailableProblem,
    InvalidInviteAcceptProblem,
    InvalidInviteProblem,
    ResetLinkInvalidProblem,
    SignupLinkInvalidProblem,
    TotpAlreadyEnrolledProblem,
    no_store,
    translate_auth_errors,
)
from ghsci.api.builtin_examples import ensure_builtin_example
from ghsci.api.dependencies import get_deployment
from ghsci.api.errors import ApiRouteNotFoundError, field_error
from ghsci.api.middleware.ratelimit import charge, report_quota
from ghsci.api.openapi import RATE_LIMIT_HEADERS, problem_responses, rate_limited
from ghsci.auth.audit import audit
from ghsci.auth.cookies import (
    INVITE_FLOW_COOKIE,
    OAUTH_BINDING_COOKIE,
    CookieSpec,
    clear_invite_flow_cookie,
    clear_oauth_binding_cookie,
    clear_session_cookie,
    invite_flow_cookie,
    oauth_binding_cookie,
    session_cookie,
)
from ghsci.auth.emails import normalize_email
from ghsci.auth.errors import InvalidCredentialsError, RateLimitedError
from ghsci.auth.linking import (
    CreateFromInvite,
    LinkContext,
    LinkToExisting,
    LoginExisting,
    Refuse,
    approval_is_usable,
    decide,
    domain_allowed,
)
from ghsci.auth.mail import (
    Invitation,
    login_url,
    password_reset_url,
    signup_confirm_url,
)
from ghsci.auth.oauth import OAuthFlowError
from ghsci.auth.password_reset import (
    RESET_TTL,
    mint_reset_token,
    reset_token_is_valid,
    reset_token_user_id,
)
from ghsci.auth.passwords import hash_token, new_token, validate_new_password
from ghsci.auth.ratelimit import RequestRateLimiter
from ghsci.auth.sessions import utcnow
from ghsci.i18n.languages import offered
from ghsci.storage.ids import AuthUserId, new_row_id
from ghsci.storage.interfaces.identity import (
    AccessRequest,
    AuthInvite,
    AuthUser,
    IdentityRepository,
    InviteFlow,
    OAuthAccount,
    PendingSignup,
    SessionState,
    UnknownInviteError,
    UnknownUserError,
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
    ui_language: str | None = None
    """The app language the user chose; null follows the browser."""


class PreferencesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ui_language: str | None
    """An offered app language (``GET /api/v1/catalog/languages``), or null
    to follow the browser's languages."""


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


_log = logging.getLogger("ghsci.auth")


def apply_cookie(response: Response, spec: CookieSpec) -> None:
    response.set_cookie(**dataclasses.asdict(spec))


def verify_current_password(
    runtime: AuthRuntime,
    request: Request,
    user: AuthUser,
    password: str | None,
    now: datetime,
    *,
    on_failure: Callable[[], None] | None = None,
) -> None:
    """The account's current password, checked as a login checks one.

    A password oracle like a login: it spends the same failure budgets,
    reserved before the Argon2 work (§4.8), and a missing password counts as a
    wrong one. ``on_failure`` writes the caller's audit record of a wrong guess.
    """

    assert user.password_hash is not None
    email = user.email_normalized
    source = client_source(request)
    runtime.limiter_account.reserve(email, now)
    runtime.limiter_source.reserve(source, now)
    if password is None or not runtime.passwords.verify(user.password_hash, password):
        runtime.record_sign_in_failure(email, source, now)
        if on_failure is not None:
            on_failure()
        raise InvalidCredentialsError()
    runtime.limiter_account.record_success(email)


def reread_verified_user(repo: IdentityRepository, user: AuthUser) -> AuthUser:
    """``user`` as it is now; call it first in the transaction that grants what
    the password check was for. Argon2 runs outside the write lock, so a reset
    can commit in between, and the old password must then open nothing."""

    try:
        current = repo.get_user(user.id)
    except UnknownUserError as exc:
        raise InvalidCredentialsError() from exc
    if current.status != "active" or current.password_hash != user.password_hash:
        raise InvalidCredentialsError()
    return current


def _count_public_auth_request(
    runtime: AuthRuntime, request: Request, now: datetime
) -> None:
    """Charge unauthenticated invite/OAuth work, per source and deployment-wide,
    before doing any of it."""

    charge(
        request,
        now,
        policy="public-auth",
        limiter=runtime.limiter_public_auth,
        key=client_source(request),
        global_limiter=runtime.limiter_public_auth_global,
    )


def _report_sign_in_quota(runtime: AuthRuntime, request: Request) -> None:
    """The caller's own failed-attempt budget, by source address. Not the
    account's: its count includes other people's attempts on that account."""

    report_quota(request, "sign-in", runtime.limiter_source, client_source(request))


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
        ui_language=user.ui_language,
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


def _live_invite_to_accept(invite: AuthInvite | None, now: datetime) -> AuthInvite:
    """:func:`_live_invite`, refused as the accept route's own problem."""
    try:
        return _live_invite(invite, now)
    except InvalidInviteProblem as exc:
        raise InvalidInviteAcceptProblem() from exc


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
        client_ip=client_address(request),
        user_agent=request.headers.get("user-agent"),
        mfa_verified_at=mfa_verified_at,
    )
    apply_cookie(
        response,
        session_cookie(
            runtime.settings, raw, max_age_s=_session_max_age(runtime, user)
        ),
    )


# --- routes ----------------------------------------------------------


@router.post(
    "/login",
    response_model=UserOut,
    responses={**problem_responses(401, 503), **rate_limited()},
)
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    identity: OptionalIdentityDep,
) -> UserOut:
    runtime = require_auth_runtime(request)
    now = utcnow()
    email = normalize_email(body.email)
    source = client_source(request)
    _report_sign_in_quota(runtime, request)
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
                runtime.record_sign_in_failure(email, source, now)
                # No actor id: there may be no account, and inventing one
                # would let the audit trail confirm which emails exist.
                audit("auth.login", outcome="failure", request=request)
                raise InvalidCredentialsError()
            assert user is not None and user.password_hash is not None
            if not runtime.passwords.verify(user.password_hash, body.password):
                runtime.record_sign_in_failure(email, source, now)
                audit(
                    "auth.login",
                    outcome="failure",
                    request=request,
                    actor_id=str(user.id),
                )
                raise InvalidCredentialsError()
            runtime.limiter_account.record_success(email)
            rehashed = (
                runtime.passwords.hash(body.password)
                if runtime.passwords.needs_rehash(user.password_hash)
                else None
            )
            with repo.transaction():
                # After an Argon2 parameter change, one of two sign-ins at the
                # same moment is refused too: the other just upgraded the hash.
                user = reread_verified_user(repo, user)
                if rehashed is not None:
                    repo.set_password(user.id, rehashed, changed_at=now)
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
    audit(
        "auth.login",
        request=request,
        actor_id=str(user.id),
        reason="pending_mfa" if state == "pending_mfa" else None,
    )
    no_store(response)
    return _user_out(user, mfa_required=state == "pending_mfa")


@router.post("/logout", status_code=204, response_class=Response)
def logout(request: Request, response: Response, identity: OptionalIdentityDep) -> None:
    """Idempotent (§9.4): no valid session still answers 204 + a cleared
    cookie."""

    runtime = get_auth_runtime(request)
    if runtime is not None and identity is not None:
        with runtime.store.repository() as repo:
            runtime.sessions.revoke(repo, identity.raw_token, now=utcnow())
        audit("auth.logout", request=request, actor_id=str(identity.user.id))
    if runtime is not None:
        apply_cookie(response, clear_session_cookie(runtime.settings))
    no_store(response)


@router.get("/me", response_model=UserOut)
def me(response: Response, identity: IdentityAnyDep) -> UserOut:
    """The SPA's session probe — cheap, 401-never-redirect, and accepts a
    ``pending_mfa`` session so a refresh mid-challenge can resume (§9.4)."""

    no_store(response)
    return _user_out(
        identity.user, mfa_required=identity.session.state == "pending_mfa"
    )


@router.patch(
    "/me/preferences", response_model=UserOut, responses=problem_responses(503)
)
def update_preferences(
    body: PreferencesRequest,
    request: Request,
    response: Response,
    identity: CurrentUserDep,
) -> UserOut:
    """The signed-in user's own preferences, saved to the account so they
    follow the user to another device: today, the app language. Only an
    offered language is accepted (preview ones only where this deployment
    lists them)."""
    runtime = require_auth_runtime(request)
    deployment = get_deployment(request)
    previews = deployment.i18n.preview_languages if deployment is not None else []
    if body.ui_language is not None and body.ui_language not in {
        language.tag for language in offered(previews)
    }:
        raise field_error(
            ("body", "ui_language"),
            f"{body.ui_language!r} is not an offered language",
            input=body.ui_language,
        )
    with translate_auth_errors(), runtime.store.repository() as repo:
        user = repo.set_ui_language(identity.user.id, body.ui_language)
    audit("auth.preferences.update", request=request, actor_id=str(user.id))
    no_store(response)
    return _user_out(user, mfa_required=False)


@router.post(
    "/invites/probe",
    response_model=ProbeResponse,
    responses={**problem_responses(404, 503), **rate_limited()},
)
def probe_invite(
    body: ProbeRequest, request: Request, response: Response
) -> ProbeResponse:
    """Validate a token (arriving from the URL fragment via POST — §4.5) and
    set the one-time invite-flow cookie that later carries the association
    into an OAuth start without a token in any URL."""

    runtime = require_auth_runtime(request)
    now = utcnow()
    with translate_auth_errors():
        _count_public_auth_request(runtime, request, now)
        with runtime.store.repository() as repo:
            invite = _live_invite(
                repo.get_invite_by_token_hash(hash_token(body.token)), now
            )
            existing = repo.get_user_by_email(invite.email_normalized) is not None
            raw_flow = new_token()
            repo.create_invite_flow(
                InviteFlow(
                    # Keyed by the HASH of the cookie value, exactly like a
                    # session: the cookie alone locates the row, and the raw
                    # value never exists at rest. `flow_hmac` is then the
                    # second factor — forging a row id is not enough without
                    # the server secret.
                    id=hash_token(raw_flow),
                    invite_id=invite.id,
                    flow_hmac=runtime.sessions.fingerprint(raw_flow) or "",
                    created_at=now,
                    expires_at=now + timedelta(minutes=10),
                )
            )
    apply_cookie(response, invite_flow_cookie(runtime.settings, raw_flow))
    no_store(response)
    return ProbeResponse(
        email=invite.email_normalized,
        role=invite.role,
        expires_at=invite.expires_at,
        existing_account=existing,
    )


def _seed_example_for_new_account(request: Request, user_id: str) -> None:
    """Give a brand-new account its own copy of each built-in example (§6.4).

    Ownership is fail-closed, so the server-seeded fixture — owned by nobody —
    is invisible to every account; without this a user who just signed up saw
    an empty project list. Never fatal, and never for a recovery/link path: an
    existing account already has its copy, and re-running this would be a
    second one.
    """
    ensure_builtin_example(
        request.app.state.control_plane,
        request.app.state.maintenance_backend.project_anchor,
        user_id,
    )


@router.post(
    "/invites/accept",
    response_model=UserOut,
    responses={**problem_responses(503), **rate_limited()},
)
def accept_invite(
    body: AcceptRequest,
    request: Request,
    response: Response,
    identity: OptionalIdentityDep,
) -> UserOut:
    """Create the account — or, for an existing account, reset its password
    (§4.5 recovery) — then establish a session. One transaction; the invite
    can be redeemed exactly once."""

    runtime = require_auth_runtime(request)
    now = utcnow()
    with translate_auth_errors():
        _count_public_auth_request(runtime, request, now)
        password = validate_new_password(body.password)

        # Reject an unknown/expired/revoked token before paying Argon2's
        # deliberately high CPU and memory cost. The token is 256 random bits,
        # so this lookup does not create a practical enumeration channel. The
        # transaction re-reads it below: this first check is only an admission
        # gate and never authorizes redemption.
        with runtime.store.repository() as repo:
            _live_invite_to_accept(
                repo.get_invite_by_token_hash(hash_token(body.token)), now
            )

        password_hash = runtime.passwords.hash(password)
        with runtime.store.repository() as repo:
            with repo.transaction():
                live = _live_invite_to_accept(
                    repo.get_invite_by_token_hash(hash_token(body.token)), now
                )
                existing = repo.get_user_by_email(live.email_normalized)
                if existing is None:
                    user = repo.create_user(
                        user_id=AuthUserId(new_row_id()),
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
                    # Recovery is the remedy for a taken-over account, so it
                    # ends every credential the taker could have made (§4.10).
                    repo.revoke_access_tokens_for_user(user.id, at=now)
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
    # Same condition the audit reason uses: a recovery reset is not a new
    # account, and only a new one is missing its example.
    if existing is None:
        _seed_example_for_new_account(request, str(user.id))
    audit(
        "auth.invite.accept",
        request=request,
        actor_id=str(user.id),
        purpose=live.purpose,
        reason="recovery" if existing is not None else "created",
    )
    apply_cookie(response, clear_invite_flow_cookie(runtime.settings))
    no_store(response)
    return _user_out(user, mfa_required=state == "pending_mfa")


@router.post(
    "/password",
    status_code=204,
    response_class=Response,
    responses=problem_responses(429, 503),
)
def change_password(
    body: PasswordChangeRequest,
    request: Request,
    response: Response,
    identity_any: CurrentUserDep,
) -> None:
    """Active session only; rotates it and revokes every other one, and every
    personal access token (§9.4, §4.10). ``current_password`` is required iff
    a hash exists — an OAuth-only user sets their first password without
    one."""

    runtime = require_auth_runtime(request)
    now = utcnow()
    with translate_auth_errors():
        user = identity_any.user
        if user.password_hash is not None:
            verify_current_password(runtime, request, user, body.current_password, now)
        password = validate_new_password(body.new_password)
        new_hash = runtime.passwords.hash(password)
        with runtime.store.repository() as repo:
            with repo.transaction():
                reread_verified_user(repo, user)
                repo.set_password(user.id, new_hash, changed_at=now)
                repo.revoke_sessions_for_user(user.id, now)
                # A password change is what someone does when they suspect
                # the account was used by another; a token made with the old
                # password must not outlive it.
                repo.revoke_access_tokens_for_user(user.id, at=now)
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
    audit("auth.password.change", request=request, actor_id=str(user.id))
    no_store(response)


@router.post(
    "/totp/enroll",
    response_model=TotpEnrollResponse,
    responses=problem_responses(409, 503),
)
def totp_enroll(
    request: Request, response: Response, identity: PendingIdentityDep
) -> TotpEnrollResponse:
    """Provisioning URI + recovery codes, exactly once, ``no-store`` (§4.9).
    Re-enrolling before confirmation replaces the secret (fresh QR); after
    confirmation it is a 409 — recovery is an admin re-invite."""

    runtime = require_auth_runtime(request)
    with translate_auth_errors():
        with runtime.store.repository() as repo:
            if runtime.totp.is_confirmed(repo, identity.user.id):
                raise TotpAlreadyEnrolledProblem()
            material = runtime.totp.enroll(
                repo, identity.user.id, identity.user.email, now=utcnow()
            )
    audit("auth.totp.enroll", request=request, actor_id=str(identity.user.id))
    no_store(response)
    return TotpEnrollResponse(
        provisioning_uri=material.provisioning_uri,
        recovery_codes=material.recovery_codes,
    )


@router.post(
    "/totp/verify",
    response_model=UserOut,
    responses={**problem_responses(503), **rate_limited()},
)
def totp_verify(
    body: TotpVerifyRequest,
    request: Request,
    response: Response,
    identity: PendingIdentityDep,
) -> UserOut:
    """Complete an admin login (``pending_mfa`` → rotated active session), or
    refresh the recent-MFA window on an already-active session (§4.9)."""

    runtime = require_auth_runtime(request)
    now = utcnow()
    source = client_source(request)
    _report_sign_in_quota(runtime, request)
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
                runtime.record_sign_in_failure(
                    identity.user.email_normalized, source, now
                )
                audit(
                    "auth.totp.verify",
                    outcome="failure",
                    request=request,
                    actor_id=str(identity.user.id),
                )
                raise InvalidCredentialsError()
            runtime.limiter_account.record_success(identity.user.email_normalized)
            if pending:
                with repo.transaction():
                    _establish_session(
                        runtime,
                        repo,
                        response,
                        reread_verified_user(repo, identity.user),
                        old=identity,
                        now=now,
                        request=request,
                        state="active",
                        mfa_verified_at=now,
                    )
            else:
                repo.record_mfa_verified(identity.session.id_hash, now)
    audit(
        "auth.totp.verify",
        request=request,
        actor_id=str(identity.user.id),
        reason="recovery_code" if body.recovery_code is not None else None,
    )
    no_store(response)
    return _user_out(identity.user, mfa_required=False)


# --- OAuth (§4.4, §4.6a, §4.7) ---------------------------------------


class ProvidersResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[str]
    #: Whether Create account can work here (mail is configured, §4.5); the
    #: login page offers Request access instead when it cannot.
    signup: bool = False


def _validated_next(raw: str | None) -> str | None:
    """An application-relative path, or ``None`` (§4.6a).

    Rejects absolute URLs, scheme-relative ``//host`` and anything pointing
    back at the auth pages — an open redirect here would let a phishing link
    bounce a freshly authenticated user off-site.
    """

    if not raw or not raw.startswith("/") or raw.startswith("//"):
        return None
    if raw.startswith(("/login", "/invite")):
        return None
    return raw


#: Both OAuth legs answer a redirect — on to the provider or the app, or back to
#: ``/login?error=<reason>`` on failure — except when the deployment has no
#: usable provider (503) or the caller is over its limit (429).
_OAUTH_RESPONSES: dict[int | str, dict[str, Any]] = {
    302: {
        "description": "A redirect to the provider or the app, or back to "
        "/login?error=<reason>",
        "headers": {"Location": {"schema": {"type": "string"}}, **RATE_LIMIT_HEADERS},
    },
    **problem_responses(429, 503),
}


def _oauth_failure(
    runtime: AuthRuntime, slug: str, provider: str | None = None
) -> RedirectResponse:
    """Every OAuth failure is a redirect: the browser is mid-navigation, and a
    JSON problem document would strand it on a blank page (§9.4).

    ``provider`` lets the login page add provider-specific advice; only the
    known names pass, and never anything user-specific such as an email."""

    target = f"/login?error={slug}"
    if provider in ("google", "github"):
        target += f"&provider={provider}"
    response = RedirectResponse(target, status_code=302)
    apply_cookie(response, clear_oauth_binding_cookie(runtime.settings))
    apply_cookie(response, clear_invite_flow_cookie(runtime.settings))
    return response


@router.get("/providers", response_model=ProvidersResponse)
def list_providers(request: Request, response: Response) -> ProvidersResponse:
    """Which providers are usable — a half-configured one is treated as absent
    (§4.6a), so the login page never offers a button that cannot work."""

    runtime = get_auth_runtime(request)
    no_store(response)
    if runtime is None:
        return ProvidersResponse(providers=[])
    return ProvidersResponse(
        providers=runtime.oauth.configured_providers() if runtime.oauth else [],
        signup=runtime.signup_enabled,
    )


@router.get(
    "/oauth/{provider}/start",
    status_code=302,
    response_class=RedirectResponse,
    responses=_OAUTH_RESPONSES,
)
def oauth_start(
    provider: str, request: Request, next: str | None = None
) -> RedirectResponse:
    """Begin a provider flow. A **link**, never a form POST (§4.4): top-level
    navigation is governed by no shipping CSP directive, while ``form-action``
    would block the redirect chain."""

    runtime = require_auth_runtime(request)
    if runtime.oauth is None:
        raise AuthUnavailableProblem()

    # A cross-site navigation must not be able to start a flow on someone's
    # behalf (§4.6a).
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None and fetch_site.lower() not in ("same-origin", "none"):
        return _oauth_failure(runtime, "cross_site_start", provider)

    now = utcnow()
    with translate_auth_errors():
        _count_public_auth_request(runtime, request, now)
    invite_id = None
    with runtime.store.repository() as repo:
        # The invite association arrives via the one-time cookie set by
        # /invites/probe — never as a token in this URL (§4.5).
        raw_flow = request.cookies.get(INVITE_FLOW_COOKIE)
        if raw_flow is not None:
            flow = repo.consume_invite_flow(hash_token(raw_flow), now=now)
            if flow is not None and secrets.compare_digest(
                flow.flow_hmac, runtime.sessions.fingerprint(raw_flow) or ""
            ):
                invite_id = flow.invite_id
        try:
            started = runtime.oauth.start(
                repo,
                provider,
                invite_id=invite_id,
                next_path=_validated_next(next),
                now=now,
            )
        except OAuthFlowError as exc:
            return _oauth_failure(runtime, exc.code, provider)

    redirect = RedirectResponse(started.authorize_url, status_code=302)
    apply_cookie(
        redirect, oauth_binding_cookie(runtime.settings, started.binding_value)
    )
    apply_cookie(redirect, clear_invite_flow_cookie(runtime.settings))
    redirect.headers["Cache-Control"] = NO_STORE
    return redirect


@router.get(
    "/oauth/{provider}/callback",
    status_code=302,
    response_class=RedirectResponse,
    responses=_OAUTH_RESPONSES,
)
def oauth_callback(
    provider: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
) -> RedirectResponse:
    """Complete a provider flow: consume the transaction, exchange the code,
    resolve a verified identity, then apply the §4.7 linking rules."""

    runtime = require_auth_runtime(request)
    if runtime.oauth is None:
        raise AuthUnavailableProblem()
    now = utcnow()
    with translate_auth_errors():
        _count_public_auth_request(runtime, request, now)
    if not code or not state:
        return _oauth_failure(runtime, "invalid_state", provider)

    binding = request.cookies.get(OAUTH_BINDING_COOKIE)
    try:
        with runtime.store.repository() as repo:
            # Consumes + commits, THEN performs provider I/O with no database
            # transaction open (§4.6a).
            result = runtime.oauth.callback(
                repo, provider, state=state, code=code, binding_value=binding, now=now
            )
            identity = result.identity
            # Resolve the linking decision INSIDE the write transaction. The
            # provider round trip above deliberately holds no database lock,
            # so every identity fact read before this BEGIN could have changed
            # while the request was on the network (invite revoked/expired,
            # account disabled, or another callback linked the subject).
            #
            # Every refusal raises: returning normally from this block would
            # COMMIT any mutations already made. The outer OAuthFlowError
            # handler translates the fixed slug only after rollback.
            with repo.transaction():
                invite = (
                    repo.get_invite(result.invite_id)
                    if result.invite_id is not None
                    else None
                )
                user_id_by_email = (
                    existing.id
                    if identity.email_normalized
                    and (existing := repo.get_user_by_email(identity.email_normalized))
                    is not None
                    else None
                )
                # An approval: the pending invitation held for this verified
                # address, used when no link applies (§4.7 rule 4). Only
                # looked up for an address no account holds yet.
                approval = (
                    next(
                        (
                            i
                            for i in repo.list_invites_for_email(
                                identity.email_normalized
                            )
                            if i.accepted_at is None and i.revoked_at is None
                        ),
                        None,
                    )
                    if identity.email_normalized and user_id_by_email is None
                    else None
                )
                context = LinkContext(
                    linked_user_id=(
                        account.user_id
                        if (
                            account := repo.get_oauth_account(
                                identity.provider, identity.provider_account_id
                            )
                        )
                        is not None
                        else None
                    ),
                    user_id_by_email=user_id_by_email,
                    invite=invite,
                    approval=approval,
                    allowed_email_domains=tuple(runtime.settings.allowed_email_domains),
                )
                decision = decide(identity, context, now=now)
                if isinstance(decision, Refuse):
                    raise OAuthFlowError(decision.code, decision.message)

                def link_to(user_id: AuthUserId, email: str) -> None:
                    repo.link_oauth_account(
                        OAuthAccount(
                            provider=identity.provider,
                            provider_account_id=identity.provider_account_id,
                            user_id=user_id,
                            email_at_link=email,
                            linked_at=now,
                        )
                    )

                if isinstance(decision, LoginExisting):
                    user = repo.get_user(decision.user_id)
                elif isinstance(decision, LinkToExisting):
                    user = repo.get_user(decision.user_id)
                    if user.status != "active":
                        raise OAuthFlowError(
                            "account_disabled", "This account is disabled."
                        )
                    link_to(user.id, decision.email_normalized)
                else:
                    assert isinstance(decision, CreateFromInvite)
                    live = repo.get_invite(decision.invite_id)
                    user = repo.create_user(
                        user_id=AuthUserId(new_row_id()),
                        email=decision.email_normalized,
                        email_normalized=decision.email_normalized,
                        # The provider asserted a VERIFIED address (§4.7).
                        email_verified=True,
                        display_name=identity.display_name,
                        # No password: an OAuth-only account. `POST /password`
                        # lets them set a first one without a current password.
                        password_hash=None,
                        role=live.role,
                        created_at=now,
                    )
                    link_to(user.id, decision.email_normalized)
                    if not repo.redeem_invite(
                        decision.invite_id,
                        accepted_user_id=user.id,
                        at=now,
                        # Refuses a flow begun with a token that has since been
                        # rotated. Not defensive: this path resolves the invite
                        # by id, so without it a resend mid-sign-in would still
                        # let the superseded link through. An approval was not
                        # reached through a token: it was looked up by address
                        # in this same transaction, so that is the binding.
                        flow_started_at=(
                            None if decision.via_approval else result.flow_started_at
                        ),
                    ):
                        raise OAuthFlowError(
                            "invite_required",
                            "This invitation is no longer valid.",
                        )

                # Re-read after every possible link/create mutation. DTOs are
                # immutable snapshots: a concurrent or nested status change
                # is not reflected in the object loaded above.
                user = repo.get_user(user.id)
                if user.status != "active":
                    raise OAuthFlowError(
                        "account_disabled", "This account is disabled."
                    )
                repo.record_login(user.id, now)
                if isinstance(decision, CreateFromInvite):
                    _seed_example_for_new_account(request, str(user.id))
                target = result.next_path or "/"
                redirect = RedirectResponse(target, status_code=302)
                _establish_session(
                    runtime,
                    repo,
                    redirect,
                    user,
                    old=None,
                    now=now,
                    request=request,
                    # An administrator signing in with a provider still faces
                    # the TOTP challenge (§4.9) — every admin primary
                    # authentication yields pending_mfa.
                    state=_session_state_for(user),
                )
    except OAuthFlowError as exc:
        # `exc.code` is a fixed slug from a closed set (never provider text),
        # so this cannot leak a token or a state value into the log.
        audit(
            "auth.oauth.callback",
            outcome="failure",
            request=request,
            provider=provider,
            reason=exc.code,
        )
        return _oauth_failure(runtime, exc.code, provider)

    audit(
        "auth.oauth.callback",
        request=request,
        provider=provider,
        actor_id=str(user.id),
        reason=type(decision).__name__,
        target_id=(
            str(decision.invite_id) if isinstance(decision, CreateFromInvite) else None
        ),
        via=(
            "approved_email"
            if isinstance(decision, CreateFromInvite) and decision.via_approval
            else None
        ),
    )
    apply_cookie(redirect, clear_oauth_binding_cookie(runtime.settings))
    apply_cookie(redirect, clear_invite_flow_cookie(runtime.settings))
    redirect.headers["Cache-Control"] = NO_STORE
    return redirect


class AccessRequestBody(BaseModel):
    """The public "may I have an account?" form.

    Bounded at the edge as well as in the schema: this is the one authenticated-
    by-nobody write in the API, so every field states its ceiling rather than
    inheriting one.
    """

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    note: str | None = Field(default=None, max_length=1000)
    #: Honeypot. A real browser leaves it empty because it is hidden; a bot
    #: fills every field it finds. Named plausibly on purpose — `honeypot`
    #: would be skipped by anything that reads the markup.
    company: str | None = Field(default=None, max_length=200)


@router.post(
    "/access-requests",
    status_code=202,
    responses={**problem_responses(404, 503), **rate_limited(202)},
)
def request_access(
    body: AccessRequestBody, request: Request, response: Response
) -> dict[str, str]:
    """PUBLIC. Ask an administrator for an account (§4.5).

    **Always the same 202**, whatever happens: stored, already queued, honeypot
    hit, or dropped because the queue is full. A stranger must not be able to
    use this endpoint to learn whether an address is already known — that is an
    account-enumeration oracle, and it is exactly what distinct responses would
    hand over.

    Rate limited by REQUEST COUNT, per IP and globally. A failure-count limiter
    would never fire here, because a form that accepts everything never records
    a failure.
    """

    runtime = require_auth_runtime(request)
    if not runtime.settings.access_requests_enabled:
        raise ApiRouteNotFoundError("access requests are not enabled")

    now = utcnow()
    no_store(response)
    accepted = {"status": "accepted"}

    # Counted BEFORE any work, and counting every request — duplicates and
    # honeypot hits included. Excluding the cheap paths would let a flood pick
    # one and stay under the limit.
    with translate_auth_errors():
        charge(
            request,
            now,
            policy="access-requests",
            limiter=runtime.limiter_access_requests,
            key=client_source(request),
            global_limiter=runtime.limiter_access_requests_global,
        )

    if body.company:
        # A bot. Accepted and discarded: refusing would tell it which field
        # gave it away, and it would stop filling that one.
        _log.info("access request discarded (honeypot)", extra={"event": "honeypot"})
        return accepted

    normalized = normalize_email(body.email)
    note = (body.note or "").strip() or None
    if note is not None and len(note.encode("utf-8")) > 4000:
        # The character limit above is not a byte limit; the column enforces
        # both, and reaching it should be a quiet drop rather than a 500.
        note = None

    with runtime.store.repository() as repo:
        outcome = repo.admit_access_request(
            AccessRequest(
                id=str(new_row_id()),
                email=body.email,
                email_normalized=normalized,
                note=note,
                created_at=now,
            ),
            max_pending=runtime.settings.access_request_max_pending,
        )
        if outcome == "full":
            # Dropped, and still 202. Saying "full" tells a flooder it worked.
            _log.warning(
                "access request dropped: pending queue is full",
                extra={"event": "access_request_dropped", "component": "auth"},
            )
            return accepted
    return accepted


# --- Create account (§4.5) -------------------------------------------

#: How long a sign-up confirmation link works.
_SIGNUP_TTL = timedelta(hours=24)


class SignupBody(BaseModel):
    """Create account: an address and the password it will sign in with."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str
    #: Honeypot, as on the access-request form.
    company: str | None = Field(default=None, max_length=200)


class SignupConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str
    #: The password chosen at sign-up, asked again: knowing an approved
    #: address must not be enough to plant an account the colleague confirms.
    password: str


def _silently_charged(now: datetime, *charges: tuple[RequestRateLimiter, str]) -> bool:
    """Charge each (limiter, key) in turn; False at the first refusal, with
    the later ones left uncharged. For limits that must not show as a 429."""

    try:
        for limiter, key in charges:
            limiter.record(key, now)
    except RateLimitedError:
        return False
    return True


def _mail_allowed(
    runtime: AuthRuntime, address_key: str, source: str, now: datetime
) -> bool:
    """Whether one more account mail may go to an address. Keyed on (address,
    client) so a stranger typing the address cannot spend the colleague's
    budget; the all-sources ceiling bounds how hard one mailbox can be
    flooded."""

    return _silently_charged(
        now,
        (runtime.limiter_signup_address, f"{address_key}|{source}"),
        (runtime.limiter_signup_address_all, address_key),
    )


def _complete_signup(
    runtime: AuthRuntime,
    request: Request,
    *,
    email: str,
    email_as_typed: str,
    source: str,
    password_hash: str,
    now: datetime,
) -> None:
    """Background task: everything a sign-up does that depends on the address.

    The lookup, the write (a pending sign-up, an access request, or none) and
    the mail all run after the response is sent, so the answer's timing says
    nothing about which branch was taken — a database write with a full fsync
    is as visible as a mail. ``deliver`` never raises."""

    approval: AuthInvite | None = None
    raw_token = ""
    expires_at = now + _SIGNUP_TTL
    with runtime.store.repository() as repo:
        with repo.transaction():
            existing = repo.get_user_by_email(email)
            if existing is not None:
                # Told by mail, never on the page: only the mailbox's owner
                # may learn that the address has an account.
                if existing.status != "active":
                    outcome = "ignored"
                elif _mail_allowed(runtime, email, source, now):
                    outcome = "existing"
                else:
                    outcome = "rate_limited"
            elif (
                approval := next(
                    (
                        i
                        for i in repo.list_invites_for_email(email)
                        if approval_is_usable(i, email, now)
                    ),
                    None,
                )
            ) is not None and domain_allowed(
                email, runtime.settings.allowed_email_domains
            ):
                if not _mail_allowed(runtime, email, source, now):
                    outcome = "rate_limited"
                else:
                    outcome = "pending"
                    raw_token = new_token()
                    repo.add_pending_signup(
                        PendingSignup(
                            id=str(new_row_id()),
                            email_normalized=email,
                            invite_id=approval.id,
                            password_hash=password_hash,
                            token_hash=hash_token(raw_token),
                            created_at=now,
                            expires_at=expires_at,
                        )
                    )
            elif runtime.settings.access_requests_enabled:
                approval = None  # out of the allowed domains: not an approval
                outcome = "requested"
                repo.admit_access_request(
                    AccessRequest(
                        id=str(new_row_id()),
                        email=email_as_typed,
                        email_normalized=email,
                        note=None,
                        created_at=now,
                    ),
                    max_pending=runtime.settings.access_request_max_pending,
                )
            else:
                approval = None
                outcome = "ignored"

    audit(
        "auth.signup.request",
        request=request,
        target_id=str(approval.id) if approval is not None else None,
        reason=outcome,
    )
    if outcome == "existing":
        assert existing is not None
        _mail_account(
            runtime,
            request,
            "auth.signup.mail",
            Invitation(
                email=email,
                invite_url=login_url(runtime.settings),
                purpose="signup_existing_account",
                expires_at=expires_at,
            ),
            target_id=str(existing.id),
        )
        return
    if outcome != "pending":
        return
    assert approval is not None
    # Mailed only after the transaction committed: the link must work by the
    # time it arrives.
    _mail_account(
        runtime,
        request,
        "auth.signup.mail",
        Invitation(
            email=email,
            invite_url=signup_confirm_url(runtime.settings, raw_token),
            purpose="signup_confirmation",
            expires_at=expires_at,
        ),
        target_id=str(approval.id),
    )


def _mail_account(
    runtime: AuthRuntime,
    request: Request,
    event: str,
    mail: Invitation,
    *,
    target_id: str,
) -> None:
    report = runtime.invitations.deliver(mail)
    audit(
        event,
        outcome="failure" if report.outcome == "relay_failed" else "success",
        request=request,
        target_id=target_id,
        purpose=mail.purpose,
        delivery=report.outcome,
        reason=report.error,
    )


@router.post(
    "/signup",
    status_code=202,
    responses={**problem_responses(400, 404, 503), **rate_limited(202)},
)
def signup(
    body: SignupBody,
    request: Request,
    response: Response,
    background: BackgroundTasks,
) -> dict[str, str]:
    """PUBLIC. Create an account with an email and a password (§4.5).

    **Always the same 202**, except a weak password (400, checked before
    anything is counted or looked up). The handler only counts the request,
    hashes the password and schedules the rest; a background task then looks
    the address up: one with a live member approval and no account is mailed
    a confirmation link, any other unknown address becomes an ordinary access
    request, and the owner of an existing account is mailed that they have
    one. So neither the response nor its timing depends on the address.
    """

    runtime = require_auth_runtime(request)
    if not runtime.signup_enabled:
        raise ApiRouteNotFoundError("sign-up is not available")

    now = utcnow()
    no_store(response)
    accepted = {"status": "accepted"}
    source = client_source(request)
    with translate_auth_errors():
        # Before the charge: a mistyped weak password must not spend the
        # quota of everyone behind the same NAT address.
        password = validate_new_password(body.password)
        charge(
            request,
            now,
            # Charged once whatever the address, to buckets shared by every
            # address alike, so the quota says nothing about the address.
            policy="signup",
            limiter=runtime.limiter_signup_ip,
            key=source,
            global_limiter=runtime.limiter_access_requests_global,
        )
    if body.company:
        _log.info("sign-up discarded (honeypot)", extra={"event": "honeypot"})
        return accepted
    with translate_auth_errors():
        # Inside the translation: a saturated Argon2 pool is a 429, not a 500.
        password_hash = runtime.passwords.hash(password)
    background.add_task(
        _complete_signup,
        runtime,
        request,
        email=normalize_email(body.email),
        email_as_typed=body.email,
        source=source,
        password_hash=password_hash,
        now=now,
    )
    return accepted


@router.post(
    "/signup/confirm",
    response_model=UserOut,
    responses={**problem_responses(404, 503), **rate_limited()},
)
def confirm_signup(
    body: SignupConfirmBody,
    request: Request,
    response: Response,
    identity: OptionalIdentityDep,
) -> UserOut:
    """PUBLIC. Turn a confirmation link into a member account and a session,
    in one transaction (§4.5). The password chosen at sign-up must match; a
    wrong one does not use up the link, and is limited per link. Every refusal
    is ``signup_link_invalid``."""

    runtime = require_auth_runtime(request)
    now = utcnow()
    token_hash = hash_token(body.token)
    invite_id: str | None = None
    try:
        with translate_auth_errors():
            _count_public_auth_request(runtime, request, now)
            with runtime.store.repository() as repo:
                # Argon2 outside the write transaction; the transaction below
                # re-reads the row, so a link used meanwhile still fails there.
                checked = repo.get_pending_signup_by_token_hash(token_hash)
                if (
                    checked is None
                    or checked.consumed_at is not None
                    or checked.expires_at <= now
                ):
                    # No Argon2 for a dead link: the token is 256-bit random,
                    # so there is no timing oracle to hide, and junk tokens
                    # must not hold the Argon2 permits.
                    raise SignupLinkInvalidProblem()
                # Only for a live link: reserving first let a stream of junk
                # tokens fill the limiter's key cache and push real links'
                # failure counts out of it.
                runtime.limiter_signup_confirm.reserve(token_hash, now)
                if not runtime.passwords.verify(checked.password_hash, body.password):
                    runtime.limiter_signup_confirm.record_failure(token_hash, now)
                    raise SignupLinkInvalidProblem()
                with repo.transaction():
                    pending = repo.get_pending_signup_by_token_hash(token_hash)
                    if (
                        pending is None
                        or pending.consumed_at is not None
                        or pending.expires_at <= now
                    ):
                        raise SignupLinkInvalidProblem()
                    invite_id = str(pending.invite_id)
                    email = pending.email_normalized
                    # The very approval the link was minted for: a revoked and
                    # re-issued approval is a different row, so it does not count.
                    try:
                        approval = repo.get_invite(pending.invite_id)
                    except UnknownInviteError as exc:  # swept since
                        raise SignupLinkInvalidProblem() from exc
                    if (
                        not approval_is_usable(approval, email, now)
                        or not domain_allowed(
                            email, runtime.settings.allowed_email_domains
                        )
                        or repo.get_user_by_email(email) is not None
                    ):
                        raise SignupLinkInvalidProblem()
                    user = repo.create_user(
                        user_id=AuthUserId(new_row_id()),
                        email=email,
                        email_normalized=email,
                        # Clicking the mailed link proves the address.
                        email_verified=True,
                        display_name=None,
                        password_hash=pending.password_hash,
                        role=approval.role,
                        created_at=now,
                    )
                    if not repo.consume_pending_signup(
                        pending.id, at=now
                    ) or not repo.redeem_invite(
                        approval.id,
                        accepted_user_id=user.id,
                        at=now,
                        flow_started_at=None,
                    ):
                        raise SignupLinkInvalidProblem()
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
    except SignupLinkInvalidProblem:
        audit(
            "auth.signup.confirm",
            outcome="failure",
            request=request,
            target_id=invite_id,
        )
        raise
    _seed_example_for_new_account(request, str(user.id))
    audit(
        "auth.signup.confirm",
        request=request,
        actor_id=str(user.id),
        target_id=invite_id,
    )
    no_store(response)
    return _user_out(user, mfa_required=state == "pending_mfa")


# --- Forgotten password (§4.5) ----------------------------------------


class PasswordResetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr


class PasswordResetConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str
    password: str


def _may_reset_by_mail(
    runtime: AuthRuntime, repo: IdentityRepository, user: AuthUser
) -> bool:
    """An active account. An administrator also needs a confirmed
    authenticator: a reset ends in that challenge, and without one the mailbox
    alone would be enough to enrol a new one and take the role."""

    return user.status == "active" and (
        user.role != "admin" or runtime.totp.is_confirmed(repo, user.id)
    )


def _complete_password_reset(
    runtime: AuthRuntime,
    request: Request,
    *,
    email: str,
    source: str,
    now: datetime,
) -> None:
    """Background task, for the reason ``_complete_signup`` is one: the
    answer's timing must not say whether the address has an account."""

    token = ""
    with runtime.store.repository() as repo:
        user = repo.get_user_by_email(email)
        if user is None or not _may_reset_by_mail(runtime, repo, user):
            outcome = "ignored"
        # Its own keys: sign-up mails must not use up the reset ones.
        elif not _mail_allowed(runtime, f"reset|{email}", source, now):
            outcome = "rate_limited"
        else:
            outcome = "mailed"
            token = mint_reset_token(runtime.sessions.sign_reset, user, now)
    audit(
        "auth.password.reset_request",
        request=request,
        target_id=str(user.id) if user is not None else None,
        reason=outcome,
    )
    if user is None or not token:
        return
    _mail_account(
        runtime,
        request,
        "auth.password.reset_mail",
        Invitation(
            email=email,
            invite_url=password_reset_url(runtime.settings, token),
            purpose="password_reset",
            expires_at=now + RESET_TTL,
        ),
        target_id=str(user.id),
    )


@router.post(
    "/password-reset",
    status_code=202,
    responses={**problem_responses(400, 404, 503), **rate_limited(202)},
)
def request_password_reset(
    body: PasswordResetBody,
    request: Request,
    response: Response,
    background: BackgroundTasks,
) -> dict[str, str]:
    """PUBLIC. Mail a link to choose a new password (§4.5). **Always the same
    202**: a background task looks the address up, and only an active account
    is mailed. Available where sign-up is, since both need mail."""

    runtime = require_auth_runtime(request)
    if not runtime.signup_enabled:
        raise ApiRouteNotFoundError("password reset is not available")
    now = utcnow()
    no_store(response)
    with translate_auth_errors():
        _count_public_auth_request(runtime, request, now)
    background.add_task(
        _complete_password_reset,
        runtime,
        request,
        email=normalize_email(body.email),
        source=client_source(request),
        now=now,
    )
    return {"status": "accepted"}


@router.post(
    "/password-reset/confirm",
    response_model=UserOut,
    responses={**problem_responses(400, 404, 503), **rate_limited()},
)
def confirm_password_reset(
    body: PasswordResetConfirmBody,
    request: Request,
    response: Response,
    identity: OptionalIdentityDep,
) -> UserOut:
    """PUBLIC. Set a new password from a mailed link and sign in (§4.5). Ends
    every other session and personal access token, as recovery does; an
    administrator still has to pass the authenticator challenge. Every refused
    link is ``reset_link_invalid``."""

    runtime = require_auth_runtime(request)
    now = utcnow()

    def linked_user(repo: IdentityRepository) -> AuthUser:
        user_id = reset_token_user_id(body.token)
        if user_id is None:
            raise ResetLinkInvalidProblem()
        try:
            user = repo.get_user(user_id)
        except UnknownUserError as exc:
            raise ResetLinkInvalidProblem() from exc
        if not reset_token_is_valid(
            runtime.sessions.sign_reset, body.token, user, now
        ) or not _may_reset_by_mail(runtime, repo, user):
            raise ResetLinkInvalidProblem()
        return user

    try:
        with translate_auth_errors():
            _count_public_auth_request(runtime, request, now)
            # Before Argon2, so junk tokens cannot hold its permits; the
            # transaction below checks again, so a link works once.
            with runtime.store.repository() as repo:
                linked_user(repo)
            password_hash = runtime.passwords.hash(validate_new_password(body.password))
            with runtime.store.repository() as repo, repo.transaction():
                user = linked_user(repo)
                repo.set_password(user.id, password_hash, changed_at=now)
                repo.revoke_sessions_for_user(user.id, now)
                repo.revoke_access_tokens_for_user(user.id, at=now)
                # An invitation of either kind, accepted by an existing
                # account, would set yet another one.
                for invite in repo.list_invites_for_email(user.email_normalized):
                    if invite.accepted_at is None and invite.revoked_at is None:
                        repo.revoke_invite(invite.id, now)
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
            # The owner proved the mailbox: earlier wrong guesses at the old
            # password no longer count against the new one.
            runtime.limiter_account.record_success(user.email_normalized)
    except ResetLinkInvalidProblem:
        audit("auth.password.reset", outcome="failure", request=request)
        raise
    audit("auth.password.reset", request=request, actor_id=str(user.id))
    no_store(response)
    return _user_out(user, mfa_required=state == "pending_mfa")
