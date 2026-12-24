"""Multi-user authentication and rate-limit deployment settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import (
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)

from ghsci.settings.deployment._shared import _empty_str_to_none


class AuthSettings(BaseModel):
    """Multi-user authentication (docs/architecture/21_MULTI_USER.md).

    ``mode`` is deliberately a tristate, not a boolean (§4.0): ``disabled`` is
    today's shared single-workspace behaviour with the auth routers unmounted;
    ``bootstrap`` exists only for the cutover maintenance window (auth surfaces
    live, project APIs answer 503); ``enforced`` requires a session and
    ownership everywhere. Production reaches ``enforced`` only through
    ``python -m ghsci.auth.activate`` — the startup sentinel check is symmetric,
    so editing this value cannot skip the cutover validations.

    Validation of the cross-field startup requirements (secret present and
    ≥32 bytes when ``mode != "disabled"``, TOTP keys present, sentinel state)
    lives in ``create_app_from_deployment`` — constructing a config object
    stays side-effect-free so tests can build partial ones freely.
    """

    model_config = ConfigDict(extra="forbid")

    mode: Literal["disabled", "bootstrap", "enforced"] = "disabled"

    allow_unauthenticated_network_access: bool = False
    """Explicit opt-in for serving OTHER machines while ``mode="disabled"``.

    With sign-in off the API trusts its caller — any caller may read, change
    and delete every project, factory reset included. So by default it answers
    only requests from its own machine (a loopback client address, after the
    trusted proxy's ``X-Forwarded-For``) and refuses the rest with 403
    ``unauthenticated_network_access_refused`` (``api/network_guard.py``).

    True restores the open shared workspace for a team that accepts exactly
    that, and inside a container, where every connection arrives from Docker's
    network: ``compose.yaml`` sets it AND publishes the port on 127.0.0.1 only,
    and only the two together are safe. Ignored once sign-in is on, where every
    route carries its own session gate. A deliberate act rather than a
    side-effect of ``--host 0.0.0.0``, which is a one-word change somebody makes
    to let a colleague look."""

    secret_key: SecretStr | None = None
    """≥32 bytes. HMACs ip/user-agent hashes, OAuth browser bindings,
    invite-flow cookies (§4.8) and, under a derived key, personal access
    tokens (§4.10). Rotating it signs nobody out of the browser, but it does
    end every personal access token. API-only secret: plain ``SecretStr`` so it
    is masked in every dump, including the worker transport."""

    totp_encryption_keys: SecretStr | None = None
    """Versioned AEAD key ring for TOTP secrets (§4.9), distinct from
    ``secret_key`` so the two rotate independently. Format:
    ``version:urlsafe-b64,version:urlsafe-b64,...`` — first entry is the
    active write key, the rest stay readable for decrypt-old/encrypt-new
    rotation. API-only secret: plain ``SecretStr`` so it is masked everywhere."""

    access_requests_enabled: bool = True
    """Serve the public "request access" form (§4.5). Off leaves the endpoint
    returning 404, for a deployment whose members are provisioned elsewhere."""

    access_request_max_pending: int = Field(default=500, ge=1)
    """Queue capacity. Past it a submission is DROPPED and still answered with
    the same generic 202 — telling a stranger the queue is full is telling them
    the flood worked. An admin metric records the drop."""

    access_request_max_per_ip_per_hour: int = Field(default=5, ge=1)
    access_request_max_per_hour: int = Field(default=200, ge=1)
    """Two counters, and the global one is the one that matters under a
    botnet: per-IP alone is defeated by using more IPs. Both count EVERY
    request, duplicates and honeypot hits included."""

    signup_max_per_ip_per_hour: int = Field(default=20, ge=1)
    """``POST /auth/signup`` requests per client address per hour, counted for
    every address alike (a weak-password 400 is not counted). Its own bucket,
    wider than the access-request one, so a department behind one NAT address
    is not locked out after five tries; the deployment-wide ceiling is the
    access-request one above, shared with ``POST /auth/access-requests``.
    Accepted cost: an unknown address typed here still becomes an access
    request, so one client address can file up to this many an hour this
    way — bounded by that shared ceiling and the pending-queue cap."""

    signup_max_per_address_per_hour: int = Field(default=3, ge=1)
    """Emails ``POST /auth/signup`` sends one address per hour, and apart from
    those the ones ``POST /auth/password-reset`` does, **from one client address**: keyed on the (address, source) pair, so
    someone else typing the colleague's address cannot use up the colleague's
    own budget. Past it the request still answers the same 202 and sends
    nothing: a visible 429 keyed on an address the caller typed would say
    whether it is approved."""

    signup_max_per_address_all_sources_per_hour: int = Field(default=20, ge=1)
    """Emails of each of those two kinds one address can be sent per hour from
    every client address together: the ceiling on mailbox flooding. Denying a colleague
    their mail then takes this many requests an hour, sustained, from several
    addresses. Past it the same silent 202."""

    access_request_retention_days: int = Field(default=90, ge=1)
    """How long a handled (invited/dismissed) request is kept. Pending rows are
    never swept — an unanswered request is the queue, not litter."""

    sentinel_path: Path = Path("/opt/ghsci/.auth-enforced")
    """The activation sentinel (§4.0) — outside data_dir, resets and backups
    by design. Written only by ``ghsci.auth.activate``."""

    cookie_name: str = "ghsci_session"
    """Production sets ``__Host-ghsci_session`` (browser-enforced Secure +
    Path=/ + no Domain); dev keeps a plain name because ``__Host-`` requires
    Secure, which http://localhost cannot carry (§4.2)."""

    cookie_secure: bool = True
    """Off only for http://localhost development."""

    session_idle_ttl_s: int = Field(default=7 * 24 * 3600, ge=1)
    session_absolute_ttl_s: int = Field(default=30 * 24 * 3600, ge=1)
    admin_session_idle_ttl_s: int = Field(default=12 * 3600, ge=1)
    admin_session_absolute_ttl_s: int = Field(default=7 * 24 * 3600, ge=1)
    recent_mfa_window_s: int = Field(default=60 * 60, ge=30)
    """How fresh a password/TOTP verification must be for sensitive admin
    mutations (§4.9).

    An hour, not the quarter it was. The control is against a walk-away
    session, and an hour is still well inside that; fifteen minutes made an
    ordinary administration session — work through the invite queue, look at
    who owns what, close an account — re-verify several times over, which
    trains the habit of typing a TOTP code at any prompt that asks."""

    catastrophic_recent_mfa_window_s: int = Field(default=10 * 60, ge=30)
    """Maximum age of MFA for system-wide destructive operations.

    Kept separate from the ordinary administration window: reading and working
    through the user console can remain usable for an hour, while deleting all
    projects, results or shared working data requires evidence of the admin's
    presence within ten minutes.
    """

    @model_validator(mode="after")
    def _catastrophic_window_is_not_weaker(self) -> AuthSettings:
        if self.catastrophic_recent_mfa_window_s > self.recent_mfa_window_s:
            raise ValueError(
                "catastrophic_recent_mfa_window_s must not exceed recent_mfa_window_s"
            )
        return self

    invite_ttl_s: int = 7 * 24 * 3600

    invite_mint_max_per_address_per_hour: int = 5
    invite_mint_max_per_hour: int = 200
    """Bounds how often an invitation can be MINTED for one address, and how
    many can be minted at all.

    Named for minting rather than delivery because it also fires in the default
    ``manual`` mode, where nothing is sent — claiming it bounds outbound mail
    while it fires with the mail system off would be a lie about a control.
    Bounding minting is worth wanting on its own: ``require_recent_admin`` bounds
    *who* can invite, not *how often*, and 5/hour x N addresses is otherwise
    unbounded outbound mail from one stolen admin session, which is how a
    self-hosted relay gets blocklisted.

    The global counter matches ``access_request_max_per_hour``: 100 leaves
    little headroom once a 25-person workshop, its resends and the
    access-request queue share an hour.
    """

    invite_retention_days: int = 90
    """How long an unaccepted, expired invite is kept before the sweep drops
    it. Accepted rows are never swept — they record who vouched for whom."""

    invite_max_lifetime_s: int = 30 * 24 * 3600
    invite_min_resend_lifetime_s: int = 3600
    """The ceiling on extension by resend, and the floor below which a resend
    is refused instead of clamped.

    Without the cap, 5 resends an hour against a 7-day TTL keeps an invitation
    alive forever and the sweep never collects it — an unbounded-extension
    credential. The floor stops the clamp handing back a link with seconds to
    live *after* rotation has destroyed the previous one, and subsumes the
    "already past the cap" case. Past it the answer is 409, not a longer
    extension: a month-old unanswered invitation should be re-decided.
    """

    public_base_url: AnyUrl | None = None
    """The deployment's canonical origin. Required when any OAuth provider is
    configured — ``redirect_uri`` derives from config, never from request
    headers (§4.4)."""

    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None

    @field_validator(
        "secret_key",
        "totp_encryption_keys",
        "public_base_url",
        mode="before",
    )
    @classmethod
    def _empty_is_unset(cls, value: Any) -> Any:
        return _empty_str_to_none(value)

    allowed_email_domains: list[str] = Field(default_factory=list)
    """Empty = no restriction. Non-empty: invites and OAuth identities must
    match one of these domains (§4.7)."""

    login_rate_limit_account_attempts: int = Field(default=10, ge=1)
    login_rate_limit_source_attempts: int = Field(default=50, ge=1)
    login_rate_limit_window_s: int = Field(default=15 * 60, ge=1)

    public_auth_max_per_ip_per_hour: int = Field(default=120, ge=1)
    public_auth_max_per_hour: int = Field(default=2000, ge=1)
    """Request-count budgets for invite probe/accept, sign-up confirm, password
    reset and OAuth start/callback.

    These endpoints have no reliable authentication-failure signal, so the
    login backoff limiter cannot protect them. The per-IP budget bounds one
    source; the global budget remains effective when a flood rotates sources.
    An edge-proxy request limit is still the outer, multi-process control.
    """

    argon2_max_concurrency: int = Field(default=3, ge=1)
    """Permits on the process-wide Argon2 semaphore (§4.8): each verify costs
    ~46 MiB, so this bounds hashing memory at ~140 MiB. Benchmark on the
    production host before raising."""

    access_token_default_ttl_days: int = Field(default=90, ge=1)
    access_token_max_ttl_days: int = Field(default=365, ge=1, le=365)
    """A personal access token's lifetime when none is asked for, and the most
    one may be given (§4.10). Every token expires: there is no "never". The
    ceiling can be lowered, not raised past a year."""

    access_token_rate_limit_per_minute: int = Field(default=600, ge=1)
    access_token_user_rate_limit_per_minute: int = Field(default=1200, ge=1)
    """Requests a minute, counted for each token and for all of one account's
    tokens together, so minting another token does not buy another budget.
    Browser sessions are not counted."""

    access_token_create_max_per_hour: int = Field(default=20, ge=1)
    """Tokens one account may create an hour, charged before the password is
    checked, so creating cannot be used to make the server run Argon2 at will."""

    data_export_max_per_account_per_hour: int = Field(default=5, ge=1)
    data_export_max_per_hour: int = Field(default=100, ge=1)
    """How often an account may download its own data (``GET /auth/me/export``),
    and how many downloads the deployment serves an hour in all.

    Counted per REQUEST, like invitation minting: an export succeeds, so a
    failure-count limiter would never fire. Bounded at all because each one
    walks the account's upload and project directories to report their sizes,
    and a loop of them is disk I/O the box pays for.
    """

    @model_validator(mode="after")
    def _token_default_within_ceiling(self) -> AuthSettings:
        if self.access_token_default_ttl_days > self.access_token_max_ttl_days:
            raise ValueError(
                "access_token_default_ttl_days must not exceed access_token_max_ttl_days"
            )
        if self.session_idle_ttl_s > self.session_absolute_ttl_s:
            raise ValueError(
                "session_idle_ttl_s must not exceed session_absolute_ttl_s"
            )
        if self.admin_session_idle_ttl_s > self.admin_session_absolute_ttl_s:
            raise ValueError(
                "admin_session_idle_ttl_s must not exceed admin_session_absolute_ttl_s"
            )
        return self
