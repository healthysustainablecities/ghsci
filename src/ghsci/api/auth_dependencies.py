"""Who is calling — session dependencies + the CSRF origin check.

Authentication only (21_MULTI_USER.md §9.1): *what they may touch* stays in
``api/dependencies.py``. Credential checks run in worker threads; identity
dependencies bind the storage principal on the request task after those checks.
Thread-local context changes cannot propagate back to that task. Authentication
does not use ``DbExecutionGate``, which exists to bound project storage work.

Route classes (§5.1a) map onto dependencies:

- ``session_any``   → :func:`current_identity_any` (active or ``pending_mfa``)
- ``authenticated`` → :func:`current_user` (active only)
- ``mfa_challenge`` → :func:`current_identity_pending` (pending, or active
  for the recent-MFA re-verification path)
- ``admin``         → :func:`require_admin` (active + confirmed TOTP)
- project classes   → :func:`require_session`, the mode-aware gate that
  phase 2 attaches to the protected routers.

A personal access token (§4.10, ``Authorization: Bearer ghsci_pat_…``) is
resolved by :func:`require_session` alone, and only on an operation
``api/token_scopes.py`` grants its scopes. Every other gate here refuses one —
after checking it, so a bad token always reads as a bad token — which is what
keeps tokens off token management, passwords, TOTP and administration
whatever any route's own code says. A request carrying a token and the
session cookie is refused by every gate: neither may act under the other's
rules. Only :func:`optional_identity` (logout, and the session login rotates)
ignores the header, as the public routes do: it authenticates no one.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import APIKeyCookie
from fastapi.security.utils import get_authorization_scheme_param
from starlette.concurrency import run_in_threadpool

from ghsci.api.auth_errors import (
    AmbiguousCredentialsProblem,
    AuthRequiredProblem,
    AuthUnavailableProblem,
    InsufficientScopeProblem,
    NotPermittedProblem,
    ProjectApisUnavailableProblem,
    RecentMfaRequiredProblem,
    TokenNotAcceptedProblem,
    translate_auth_errors,
)
from ghsci.api.openapi import answers
from ghsci.api.token_scopes import required_scope
from ghsci.auth.audit import Outcome, audit
from ghsci.auth.errors import InvalidAccessTokenError, RateLimitedError
from ghsci.auth.mail import (
    InvitationDelivery,
    ManualInvitationDelivery,
    build_invitation_delivery,
)
from ghsci.auth.oauth import OAuthService
from ghsci.auth.passwords import PasswordService
from ghsci.auth.ratelimit import LoginRateLimiter, RequestRateLimiter
from ghsci.auth.sessions import SessionService, utcnow
from ghsci.auth.tokens import AccessTokenService
from ghsci.auth.totp import TotpService
from ghsci.principal import set_request_principal
from ghsci.settings.deployment import AuthSettings, MailSettings
from ghsci.storage.interfaces.identity import (
    AuthSession,
    AuthUser,
    PersonalAccessToken,
)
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
    #: ``POST /auth/signup`` requests per client address; the deployment-wide
    #: ceiling is ``limiter_access_requests_global``, shared with the form.
    limiter_signup_ip: RequestRateLimiter
    #: Mails from ``POST /auth/signup`` and, under keys of their own, from
    #: ``POST /auth/password-reset``: per (address, client) per hour, and per
    #: address over every client per hour.
    limiter_signup_address: RequestRateLimiter
    limiter_signup_address_all: RequestRateLimiter
    #: Wrong passwords on ``POST /auth/signup/confirm``, keyed by the link's
    #: token hash: a failure count, since a guess is the expensive thing.
    limiter_signup_confirm: LoginRateLimiter
    #: Charged by every route that MINTS an invite token — create, convert and
    #: resend — keyed on the address, so a revoke/create/resend loop cannot
    #: reset it. Requests, not failures: minting succeeds, so a failure-count
    #: limiter would never fire.
    limiter_invite_mint: RequestRateLimiter
    limiter_invite_mint_global: RequestRateLimiter
    #: Personal access tokens (§4.10): the service, then requests counted per
    #: token and per account (both, so a second token buys no second budget),
    #: failed tokens per source (reserved before the lookup, backing off like
    #: login), creations per account (charged before the password check), and
    #: a one-a-minute budget per token and reason for auditing refusals, so a
    #: script that ignores its 429s cannot flood the journal.
    tokens: AccessTokenService
    limiter_token: RequestRateLimiter
    limiter_token_user: RequestRateLimiter
    limiter_token_failures: LoginRateLimiter
    limiter_token_create: RequestRateLimiter
    limiter_token_denial_audit: RequestRateLimiter
    #: Charged by ``POST /auth/me/export``, keyed on the account. Requests, not
    #: failures, for the same reason as minting: the export succeeds.
    limiter_data_export: RequestRateLimiter
    limiter_data_export_global: RequestRateLimiter
    #: ``None`` when no provider is fully configured — the OAuth routes then
    #: answer 503 and /auth/providers reports an empty list (§4.6a).
    oauth: OAuthService | None = None
    #: How an invite reaches its recipient. Never ``None``: "manual" is a real
    #: answer, so there is no absent case for a caller to forget to handle.
    invitations: InvitationDelivery = field(default_factory=ManualInvitationDelivery)
    #: Create account works only when mail can carry its confirmation link
    #: (``mail.mode == "smtp"``); otherwise the route is a 404 and the login
    #: page offers Request access instead.
    signup_enabled: bool = False

    def record_sign_in_failure(self, email: str, source: str, now: datetime) -> None:
        """A failed password or code counts against the account's budget and the
        source's. Each route reserves both first, in the order it answers 429."""
        self.limiter_account.record_failure(email, now)
        self.limiter_source.record_failure(source, now)


#: Wrong passwords one confirmation link may take before it backs off.
_SIGNUP_CONFIRM_MAX_FAILURES = 5


def build_auth_runtime(
    auth: AuthSettings, auth_store: AuthStore, mail: MailSettings | None = None
) -> AuthRuntime:
    """Every service the auth surface resolves off ``app.state.auth_runtime``.

    Its own function so a test can stand up the auth routers over a bare app
    without the rest of ``create_app`` — the DuckDB tier included — and still
    get the limiters, TTLs and delivery the real app wires.
    """
    if auth.totp_encryption_keys is None:
        raise ValueError("build_auth_runtime requires totp_encryption_keys")
    # A provider needs BOTH credentials and public_base_url to be usable:
    # redirect_uri comes from config and must match the registered value
    # byte-for-byte (§4.4). A half-configured provider is treated as
    # absent rather than offered and then failing at the callback.
    oauth = OAuthService(auth) if auth.public_base_url else None
    if oauth is not None and not oauth.configured_providers():
        # Construction owns an httpx pool. A canonical base URL without a
        # complete provider is valid configuration, but discarding the
        # unusable service must not discard its open sockets with it.
        oauth.close()
        oauth = None

    def per_hour(max_requests: int, *, one_key: bool = False) -> RequestRateLimiter:
        # A global budget is one counter, so a one-key map is the whole map.
        if one_key:
            return RequestRateLimiter(
                max_requests=max_requests, window_s=3600, max_keys=1
            )
        return RequestRateLimiter(max_requests=max_requests, window_s=3600)

    def sign_in_failures(max_failures: int) -> LoginRateLimiter:
        return LoginRateLimiter(
            max_failures=max_failures, window_s=auth.login_rate_limit_window_s
        )

    return AuthRuntime(
        settings=auth,
        store=auth_store,
        sessions=SessionService(auth),
        totp=TotpService(auth.totp_encryption_keys.get_secret_value()),
        passwords=PasswordService(max_concurrency=auth.argon2_max_concurrency),
        limiter_account=sign_in_failures(auth.login_rate_limit_account_attempts),
        limiter_source=sign_in_failures(auth.login_rate_limit_source_attempts),
        limiter_public_auth=per_hour(auth.public_auth_max_per_ip_per_hour),
        limiter_public_auth_global=per_hour(
            auth.public_auth_max_per_hour, one_key=True
        ),
        limiter_access_requests=per_hour(auth.access_request_max_per_ip_per_hour),
        limiter_access_requests_global=per_hour(
            auth.access_request_max_per_hour, one_key=True
        ),
        limiter_signup_ip=per_hour(auth.signup_max_per_ip_per_hour),
        limiter_signup_address=per_hour(auth.signup_max_per_address_per_hour),
        limiter_signup_address_all=per_hour(
            auth.signup_max_per_address_all_sources_per_hour
        ),
        limiter_signup_confirm=sign_in_failures(_SIGNUP_CONFIRM_MAX_FAILURES),
        limiter_invite_mint=per_hour(auth.invite_mint_max_per_address_per_hour),
        limiter_invite_mint_global=per_hour(
            auth.invite_mint_max_per_hour, one_key=True
        ),
        limiter_data_export=per_hour(auth.data_export_max_per_account_per_hour),
        limiter_data_export_global=per_hour(
            auth.data_export_max_per_hour, one_key=True
        ),
        tokens=AccessTokenService(auth),
        limiter_token=RequestRateLimiter(
            max_requests=auth.access_token_rate_limit_per_minute, window_s=60
        ),
        limiter_token_user=RequestRateLimiter(
            max_requests=auth.access_token_user_rate_limit_per_minute, window_s=60
        ),
        # Same thresholds as the login source bucket, a bucket of its own:
        # a script stuck on a revoked token must not back off its whole
        # network's sign-ins.
        limiter_token_failures=sign_in_failures(auth.login_rate_limit_source_attempts),
        limiter_token_create=per_hour(auth.access_token_create_max_per_hour),
        limiter_token_denial_audit=RequestRateLimiter(max_requests=1, window_s=60),
        oauth=oauth,
        invitations=build_invitation_delivery(mail or MailSettings()),
        # The mailed link must be absolute: without public_base_url it would
        # be a bare path no mail client can open.
        signup_enabled=(
            mail is not None
            and mail.mode == "smtp"
            and auth.public_base_url is not None
        ),
    )


@dataclass(frozen=True)
class Identity:
    """A resolved caller. ``raw_token`` lives for the request only — rotation
    and logout need it; it is never logged or stored."""

    user: AuthUser
    session: AuthSession
    raw_token: str


@dataclass(frozen=True)
class TokenIdentity:
    """A caller resolved from a personal access token: its user, narrowed by
    the token. Carries no session — nothing that rotates, revokes or
    re-verifies a session can be handed one."""

    user: AuthUser
    token: PersonalAccessToken


#: Who ``require_session`` resolved: a browser session or an access token.
#: Code that only needs the user reads ``.user`` off either.
Caller = Identity | TokenIdentity


def get_auth_runtime(request: Request) -> AuthRuntime | None:
    """``None`` in ``disabled`` mode and in bare test apps."""

    runtime: AuthRuntime | None = getattr(request.app.state, "auth_runtime", None)
    return runtime


AuthRuntimeDep = Annotated[AuthRuntime | None, Depends(get_auth_runtime)]


def require_auth_runtime(request: Request) -> AuthRuntime:
    """The auth runtime, or a 503 (``AuthUnavailableProblem``) without one."""
    runtime = get_auth_runtime(request)
    if runtime is None:
        raise AuthUnavailableProblem()
    return runtime


def _require_runtime(runtime: AuthRuntime | None) -> AuthRuntime:
    if runtime is None:
        # Auth routes are only mounted when mode != disabled, so reaching an
        # auth dependency with no runtime is a wiring bug, not a user error.
        raise AuthRequiredProblem()
    return runtime


def bearer_token(request: Request) -> str | None:
    """The credentials of an ``Authorization: Bearer`` header, else ``None``.

    Only the Bearer scheme is a credential here (case-insensitive, RFC 9110):
    a proxy's ``Basic`` header in front of a staging box is not this app's,
    and must not turn a browser's requests into "two credentials"."""

    scheme, credentials = get_authorization_scheme_param(
        request.headers.get("authorization")
    )
    return credentials if scheme.lower() == "bearer" else None


def _bind(request: Request, caller: Caller) -> None:
    # Stash so the project loaders (api/dependencies.py) can enforce ownership
    # without re-resolving the session on every project-scoped request.
    request.state.identity = caller
    # Context variables are bound by the async dependency after this worker
    # returns: setting one here would scope only the credential-check thread.


def client_address(request: Request) -> str:
    """The peer's own address, as the proxy reported it."""
    return request.client.host if request.client is not None else "unknown"


def client_source(request: Request) -> str:
    """The sender a per-source rate limit keys on.

    An IPv6 peer is keyed on its /64: one host is routinely handed a whole
    /64, so keying on the full address would let it rotate through 2^64
    fresh buckets. An IPv4-mapped IPv6 address counts as its IPv4 address.
    IPv4, and anything that is not an IP address, is the address itself.
    """
    host = client_address(request)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return host


def _audit_token(
    request: Request,
    outcome: Outcome,
    *,
    reason: str | None = None,
    token_id: str | None = None,
    user_id: str | None = None,
    operation: str | None = None,
) -> None:
    audit(
        "auth.token.use",
        outcome=outcome,
        request=request,
        actor_id=user_id,
        token_id=token_id,
        reason=reason,
        operation=operation,
        project_id=request.path_params.get("project_id"),
    )


def _audit_token_denial(
    runtime: AuthRuntime,
    request: Request,
    reason: str,
    *,
    token: PersonalAccessToken,
    operation: str | None = None,
) -> None:
    """Refusals of a valid token are audited once a minute per token and
    reason: the first says what happened, the rest would only be volume."""

    try:
        runtime.limiter_token_denial_audit.record(f"{token.id}:{reason}", utcnow())
    except RateLimitedError:
        return
    _audit_token(
        request,
        "denied",
        reason=reason,
        token_id=token.id,
        user_id=str(token.user_id),
        operation=operation,
    )


def _authenticate_token(
    request: Request, runtime: AuthRuntime, raw: str, *, now: datetime
) -> tuple[PersonalAccessToken, AuthUser]:
    """Who the token is, or the generic 401 — never anything more specific.

    A token arriving with the session cookie is refused before it is looked
    at, so the answer does not depend on which of the two is valid. Failures
    are charged to the source and audited with the token and its owner when
    the public id named a real one, so a guess against a known token shows.
    """

    if runtime.settings.cookie_name in request.cookies:
        raise AmbiguousCredentialsProblem()
    source = client_source(request)
    with translate_auth_errors():
        runtime.limiter_token_failures.reserve(source, now)
        try:
            with runtime.store.repository() as repo:
                return runtime.tokens.resolve(repo, raw, now=now)
        except InvalidAccessTokenError as exc:
            runtime.limiter_token_failures.record_failure(source, now)
            _audit_token(
                request,
                "failure",
                reason=exc.reason,
                token_id=exc.token_id,
                user_id=exc.user_id,
            )
            raise


def _refuse_bearer(request: Request, runtime: AuthRuntime) -> None:
    """For every dependency but ``require_session``: a token is never accepted
    here, whatever the route. Authenticated first, so a bad token is a 401 and
    a good one is refused by name."""

    raw = bearer_token(request)
    if raw is None:
        return
    token, _ = _authenticate_token(request, runtime, raw, now=utcnow())
    _audit_token_denial(runtime, request, "token_not_accepted", token=token)
    raise TokenNotAcceptedProblem()


def _resolve_token(request: Request, runtime: AuthRuntime, raw: str) -> TokenIdentity:
    """``require_session``'s token path: authenticate, then the operation's
    scope, then the per-token and per-account budgets, then the throttled
    last-use stamp. Checked in that order, so a refusal never costs the token
    budget it did not spend and a 429 is only ever said to the token's holder.
    """

    now = utcnow()
    token, user = _authenticate_token(request, runtime, raw, now=now)
    needed = required_scope(request)
    if needed is None:
        _audit_token_denial(runtime, request, "token_not_accepted", token=token)
        raise TokenNotAcceptedProblem()
    scope, operation = needed
    if scope not in token.scopes:
        _audit_token_denial(
            runtime, request, "insufficient_scope", token=token, operation=operation
        )
        raise InsufficientScopeProblem(scope)
    with translate_auth_errors():
        try:
            runtime.limiter_token.record(token.id, now)
            runtime.limiter_token_user.record(str(user.id), now)
        except RateLimitedError:
            _audit_token_denial(
                runtime, request, "rate_limited", token=token, operation=operation
            )
            raise
        with runtime.store.repository() as repo:
            first_in_interval = runtime.tokens.touch_if_stale(repo, token, now=now)
    # Every use that changes something, and the first read of each interval —
    # the moment `last_used_at` moves — so the trail shows a token at work
    # without one line per tile.
    if first_in_interval or request.method not in ("GET", "HEAD"):
        _audit_token(
            request,
            "success",
            token_id=token.id,
            user_id=str(user.id),
            operation=operation,
        )
    caller = TokenIdentity(user=user, token=token)
    _bind(request, caller)
    return caller


def _resolve_identity(request: Request, runtime: AuthRuntime) -> Identity | None:
    _refuse_bearer(request, runtime)
    return _resolve_session(request, runtime)


def _resolve_session(request: Request, runtime: AuthRuntime) -> Identity | None:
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
    _bind(request, identity)
    return identity


def request_identity(request: Request) -> Caller | None:
    """The caller resolved earlier this request by ``require_session`` (or a
    sibling session dependency) — a session or an access token — or ``None``
    in ``disabled`` mode / before resolution. The ownership guard reads this
    rather than re-resolving."""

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
async def current_identity_any(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``session_any`` — ``/me``: active or pending, so a refresh mid-MFA
    can resume the challenge."""

    identity = await run_in_threadpool(
        _resolve_identity, request, _require_runtime(runtime)
    )
    if identity is None:
        raise AuthRequiredProblem()
    set_request_principal(str(identity.user.id))
    return identity


@answers(401)
async def current_user(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``authenticated`` — a fully active session; ``pending_mfa`` is not
    logged in (§4.9)."""

    identity = await current_identity_any(request, runtime, _scheme)
    if identity.session.state != "active":
        raise AuthRequiredProblem()
    return identity


@answers(401)
async def current_identity_pending(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``mfa_challenge`` — the TOTP endpoints: a pending session mid-login,
    or an active one re-verifying for the recent-MFA window."""

    return await current_identity_any(request, runtime, _scheme)


async def optional_identity(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity | None:
    """``optional_session`` — idempotent logout, and the old session login and
    invite acceptance rotate. A bearer header is ignored here, as on the
    public routes: these act on the browser session or on nothing, so a token
    has nothing to authenticate (logging out never revokes one)."""

    if runtime is None:
        return None
    identity = await run_in_threadpool(_resolve_session, request, runtime)
    set_request_principal(str(identity.user.id) if identity is not None else None)
    return identity


@answers(401, 403)
async def require_admin(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Identity:
    """``admin`` — active session + admin role + **confirmed TOTP** (§4.9:
    an administrator without a confirmed authenticator has no administrator
    privileges, in every mode)."""

    checked = _require_runtime(runtime)
    identity = await current_user(request, checked, _scheme)
    if identity.user.role != "admin":
        raise NotPermittedProblem()

    def confirmed() -> bool:
        with checked.store.repository() as repo:
            return checked.totp.is_confirmed(repo, identity.user.id)

    if not await run_in_threadpool(confirmed):
        raise NotPermittedProblem()
    return identity


@answers(401, 403)
async def require_admin_gate(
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
    return await require_admin(request, runtime, _scheme)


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
async def require_session(
    request: Request,
    runtime: AuthRuntimeDep,
    _scheme: Annotated[str | None, Depends(session_cookie_scheme)] = None,
) -> Caller | None:
    """The mode-aware project-surface gate (§4.0), attached per-router in
    phase 2:

    - ``disabled`` (no runtime) → ``None``: legacy shared behaviour. An
      ``Authorization`` header is ignored, like the session cookie: there are
      no accounts for a credential to name.
    - ``bootstrap`` → **503** for the whole project surface, reads and
      writes — nothing may be created unowned or edited mid-adoption.
    - ``enforced`` → an active session, or an access token whose scopes
      cover the operation (§4.10), or the generic 401.
    """

    if runtime is None:
        return None
    if runtime.settings.mode == "bootstrap":
        raise ProjectApisUnavailableProblem()
    raw = bearer_token(request)
    if raw is not None:
        caller = await run_in_threadpool(_resolve_token, request, runtime, raw)
        set_request_principal(str(caller.user.id))
        return caller
    return await current_user(request, runtime, _scheme)


IdentityAnyDep = Annotated[Identity, Depends(current_identity_any)]
CurrentUserDep = Annotated[Identity, Depends(current_user)]
PendingIdentityDep = Annotated[Identity, Depends(current_identity_pending)]
OptionalIdentityDep = Annotated[Identity | None, Depends(optional_identity)]
AdminDep = Annotated[Identity, Depends(require_admin)]
RecentAdminDep = Annotated[Identity, Depends(require_recent_admin)]
SessionDep = Annotated[Caller | None, Depends(require_session)]
