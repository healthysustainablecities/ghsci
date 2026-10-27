"""Who is calling — session dependencies + the CSRF origin check.

Authentication only (21_MULTI_USER.md §9.1): *what they may touch* stays in
``api/dependencies.py``. Every dependency here is a plain ``def`` — FastAPI
threadpools them, keeping SQLite reads and Argon2 off the event loop — and
none goes anywhere near ``DbExecutionGate``, which exists to bound DuckDB.

Route classes (§5.1a) map onto dependencies:

- ``session_any``   → :func:`current_identity_any` (active or ``pending_mfa``)
- ``authenticated`` → :func:`current_user` (active only)
- ``mfa_challenge`` → :func:`current_identity_pending` (pending, or active
  for the recent-MFA re-verification path)
- ``admin``         → :func:`require_admin` (active + confirmed TOTP)
- project classes   → :func:`require_session`, the mode-aware gate that
  phase 2 attaches to the protected routers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import APIKeyCookie

from ghsci.api.auth_errors import (
    AuthRequiredProblem,
    NotPermittedProblem,
    ProjectApisUnavailableProblem,
    RecentMfaRequiredProblem,
)
from ghsci.api.openapi import answers
from ghsci.auth.mail import InvitationDelivery, ManualInvitationDelivery
from ghsci.auth.oauth import OAuthService
from ghsci.auth.passwords import PasswordService
from ghsci.auth.ratelimit import LoginRateLimiter, RequestRateLimiter
from ghsci.auth.sessions import SessionService, utcnow
from ghsci.auth.totp import TotpService
from ghsci.principal import set_request_principal
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.interfaces.identity import AuthSession, AuthUser
from ghsci.storage.sqlite.auth_store import AuthStore

# The OpenAPI security scheme (§2.6): auto_error=False so the 401 is our RFC
# 9457 problem, not FastAPI's bare HTTPException. The schema always carries
# the dev cookie name — production renames it to __Host-ghsci_session via
# settings, which cannot be expressed in a static schema; the canonical
# documentation app pins this name deliberately (§4.0).
session_cookie_scheme = APIKeyCookie(name="ghsci_session", auto_error=False)


@dataclass(frozen=True)
class AuthRuntime:
    """Everything the auth surface needs, built once by the app factory."""

    settings: AuthSettings
    store: AuthStore
    sessions: SessionService
    totp: TotpService
    passwords: PasswordService
    limiter_account: LoginRateLimiter
    limiter_source: LoginRateLimiter
    #: Counts unauthenticated invite and OAuth requests before database,
    #: Argon2, or provider work. Login's failure limiter is not suitable:
    #: these endpoints have no trustworthy failure signal to record.
    limiter_public_auth: RequestRateLimiter
    limiter_public_auth_global: RequestRateLimiter
    #: Counts REQUESTS, not failures — the access-request form accepts
    #: everything it is given, so a failure-count limiter would never fire.
    limiter_access_requests: RequestRateLimiter
    limiter_access_requests_global: RequestRateLimiter
    #: Charged by every route that MINTS an invite token — create, convert and
    #: resend — keyed on the address, so a revoke/create/resend loop cannot
    #: reset it. Requests, not failures: minting succeeds, so a failure-count
    #: limiter would never fire.
    limiter_invite_mint: RequestRateLimiter
    limiter_invite_mint_global: RequestRateLimiter
    #: ``None`` when no provider is fully configured — the OAuth routes then
    #: answer 503 and /auth/providers reports an empty list (§4.6a).
    oauth: OAuthService | None = None
    #: How an invite reaches its recipient. Never ``None``: "manual" is a real
    #: answer, so there is no absent case for a caller to forget to handle.
    invitations: InvitationDelivery = field(default_factory=ManualInvitationDelivery)


@dataclass(frozen=True)
class Identity:
    """A resolved caller. ``raw_token`` lives for the request only — rotation
    and logout need it; it is never logged or stored."""

    user: AuthUser
    session: AuthSession
    raw_token: str


def get_auth_runtime(request: Request) -> AuthRuntime | None:
    """``None`` in ``disabled`` mode and in bare test apps."""

    runtime: AuthRuntime | None = getattr(request.app.state, "auth_runtime", None)
    return runtime


AuthRuntimeDep = Annotated[AuthRuntime | None, Depends(get_auth_runtime)]


def _require_runtime(runtime: AuthRuntime | None) -> AuthRuntime:
    if runtime is None:
        # Auth routes are only mounted when mode != disabled, so reaching an
        # auth dependency with no runtime is a wiring bug, not a user error.
        raise AuthRequiredProblem()
    return runtime


def _resolve_identity(request: Request, runtime: AuthRuntime) -> Identity | None:
    raw = request.cookies.get(runtime.settings.cookie_name)
    if raw is None:
        return None
    now = utcnow()
    with runtime.store.repository() as repo:
        pair = runtime.sessions.resolve(repo, raw, now=now)
        if pair is None:
            return None
        session, user = pair
        runtime.sessions.touch_if_stale(repo, session, user, now=now)
    identity = Identity(user=user, session=session, raw_token=raw)
    # Stash so the project loaders (api/dependencies.py) can enforce ownership
    # without re-resolving the session on every project-scoped request.
    request.state.identity = identity
    # And bind the same id where code with no `Request` can reach it: a storage
    # adapter scoping a transaction to a tenant runs far below anything that has
    # seen HTTP (ADR 0007 P0 seam 5). Bound HERE because this is the one funnel
    # every session dependency passes through — binding it in each of them would
    # be five chances for one route to be scoped by nobody.
    set_request_principal(str(user.id))
    return identity


def request_identity(request: Request) -> Identity | None:
    """The identity resolved earlier this request by ``require_session`` (or a
    sibling session dependency), or ``None`` in ``disabled`` mode / before
    resolution. The ownership guard reads this rather than re-resolving."""

    return getattr(request.state, "identity", None)


def request_owner_id(request: Request) -> str | None:
    """The acting user's id as an owner value, or ``None`` in ``disabled`` mode.

    One place, because this is what roots the upload sandbox (§6.1): every
    caller that derives an upload directory needs exactly this value, and three
    hand-rolled copies of it were three chances for one endpoint to read from
    the wrong user's root.
    """

    identity = request_identity(request)
    return None if identity is None else str(identity.user.id)


# --- route-class dependencies (§5.1a) --------------------------------


@answers(401)
def current_identity_any(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``session_any`` — ``/me``: active or pending, so a refresh mid-MFA
    can resume the challenge."""

    identity = _resolve_identity(request, _require_runtime(runtime))
    if identity is None:
        raise AuthRequiredProblem()
    return identity


@answers(401)
def current_user(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``authenticated`` — a fully active session; ``pending_mfa`` is not
    logged in (§4.9)."""

    identity = _resolve_identity(request, _require_runtime(runtime))
    if identity is None or identity.session.state != "active":
        raise AuthRequiredProblem()
    return identity


@answers(401)
def current_identity_pending(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``mfa_challenge`` — the TOTP endpoints: a pending session mid-login,
    or an active one re-verifying for the recent-MFA window."""

    identity = _resolve_identity(request, _require_runtime(runtime))
    if identity is None:
        raise AuthRequiredProblem()
    return identity


def optional_identity(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity | None:
    """``optional_session`` — idempotent logout."""

    if runtime is None:
        return None
    return _resolve_identity(request, runtime)


@answers(401, 403)
def require_admin(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``admin`` — active session + admin role + **confirmed TOTP** (§4.9:
    an administrator without a confirmed authenticator has no administrator
    privileges, in every mode)."""

    checked = _require_runtime(runtime)
    identity = _resolve_identity(request, checked)
    if identity is None or identity.session.state != "active":
        raise AuthRequiredProblem()
    if identity.user.role != "admin":
        raise NotPermittedProblem()
    with checked.store.repository() as repo:
        if not checked.totp.is_confirmed(repo, identity.user.id):
            raise NotPermittedProblem()
    return identity


@answers(401, 403)
def require_admin_gate(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity | None:
    """The mode-aware admin gate for the ``/system`` router, attached at router
    level (§4.0). ``disabled`` (no runtime) → ``None``: legacy shared access,
    zero behaviour change. ``bootstrap``/``enforced`` → a real, TOTP-confirmed
    administrator or the generic 401/403 — factory reset must never run
    unauthenticated once auth is on. Distinct from :func:`require_admin` (which
    always requires an admin, for the admin router's own routes)."""

    if runtime is None:
        return None
    return require_admin(request, runtime, _scheme)


AdminGateDep = Annotated[Identity | None, Depends(require_admin_gate)]


@answers(401, 403)
def require_recent_admin(
    admin: Annotated[Identity, Depends(require_admin)],
    runtime: AuthRuntimeDep,
) -> Identity:
    """``admin_recent`` — :func:`require_admin` plus the ordinary §4.9
    recent-MFA window: a walk-away session must not be usable to take the
    application over, so the account-lifecycle mutations (invites, role and
    status changes, deletion, transfer, export) all re-verify. A named
    dependency, not an in-handler call, so the route-policy structural test
    proves every such operation carries it. Distinct from
    :func:`require_recent_admin_gate` (mode-aware, catastrophic window, for
    the ``/system`` surface)."""

    checked = _require_runtime(runtime)
    if not checked.sessions.has_recent_mfa(admin.session, now=utcnow()):
        raise RecentMfaRequiredProblem()
    return admin


@answers(401, 403)
def require_recent_admin_gate(
    request: Request,
    admin: AdminGateDep,
    runtime: AuthRuntimeDep,
) -> Identity | None:
    """Mode-aware step-up gate for catastrophic ``/system`` mutations.

    ``disabled`` retains the legacy deployment behavior. Once authentication is
    enabled, the inherited :func:`require_admin_gate` establishes a real,
    TOTP-confirmed administrator and this dependency additionally requires the
    stricter catastrophic freshness window. Keeping this as a named dependency
    lets the route-policy structural test prove every sensitive system operation
    carries it.
    """

    if admin is None:
        return None
    checked = _require_runtime(runtime)
    if not checked.sessions.has_recent_mfa(
        admin.session,
        now=utcnow(),
        max_age_s=checked.settings.catastrophic_recent_mfa_window_s,
    ):
        raise RecentMfaRequiredProblem()
    return admin


@answers(401, 503)
def require_session(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity | None:
    """The mode-aware project-surface gate (§4.0), attached per-router in
    phase 2:

    - ``disabled`` (no runtime) → ``None``: legacy shared behaviour.
    - ``bootstrap`` → **503** for the whole project surface, reads and
      writes — nothing may be created unowned or edited mid-adoption.
    - ``enforced`` → an active session or the generic 401.
    """

    if runtime is None:
        return None
    if runtime.settings.mode == "bootstrap":
        raise ProjectApisUnavailableProblem()
    identity = _resolve_identity(request, runtime)
    if identity is None or identity.session.state != "active":
        raise AuthRequiredProblem()
    return identity


IdentityAnyDep = Annotated[Identity, Depends(current_identity_any)]
CurrentUserDep = Annotated[Identity, Depends(current_user)]
PendingIdentityDep = Annotated[Identity, Depends(current_identity_pending)]
OptionalIdentityDep = Annotated[Identity | None, Depends(optional_identity)]
AdminDep = Annotated[Identity, Depends(require_admin)]
RecentAdminDep = Annotated[Identity, Depends(require_recent_admin)]
SessionDep = Annotated[Identity | None, Depends(require_session)]
