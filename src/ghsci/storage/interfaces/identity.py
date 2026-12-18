"""``IdentityRepository`` port — users, invites, sessions, OAuth, TOTP.

Implemented by ``storage/sqlite/repositories/identity.py`` over
``data/auth.sqlite`` (21_MULTI_USER.md §7; ADR 0004). Mirrors the
``project_config`` port's shape: frozen pydantic DTOs, typed errors carrying a
stable ``code``, one Protocol.

Secrets never cross this boundary raw. Callers pass session ids, invite
tokens and recovery codes **already hashed** (SHA-256), browser bindings and
personal access tokens already HMAC'd, and TOTP secrets already
AEAD-encrypted — the repository stores and compares opaque values. The one plaintext-adjacent field is
``AuthUser.password_hash``, which is an Argon2 *hash* the login path needs
back for verification.

Concurrency-sensitive transitions (invite redemption, last-admin guards,
recovery-code redemption, transaction/flow consumption, TOTP time-step
claims) are **conditional writes inside the repository**, not
read-then-write in a service: the adapter runs them under ``BEGIN
IMMEDIATE`` and decides by row count, so two racing requests get one winner
(same discipline as ADR 0003 D7). Multi-step flows compose via
``transaction()`` — ``atomic()`` is reentrant, so nested repository calls
join the outer transaction.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import AuthInviteId, AuthUserId

UserRole = Literal["admin", "member"]
UserStatus = Literal["active", "disabled"]
SessionState = Literal["active", "pending_mfa"]
InvitePurpose = Literal["invite", "account_recovery"]

#: What happened to the invitation mail, persisted. Wider than the delivery
#: layer's own `DeliveryOutcome` by one value: `unknown` covers both a row that
#: predates the delivery columns and a process that died between the two writes
#: bracketing an attempt. Declared HERE because storage owns what it persists —
#: `auth/mail.py` must never become an import target for `storage/`.
DeliveryState = Literal["unknown", "manual", "relay_sent", "relay_failed"]

#: Every spelling the column can hold — current and legacy — to the current one.
#:
#: Rows written before the relay-named vocabulary say `sent`/`failed`, and they
#: are mapped on READ rather than migrated: `UPDATE ... SET` is forbidden in the
#: identity series (tests/unit/storage/test_migration_runner.py) because
#: `auth.sqlite` outlives every data reset, so its migrations run on live
#: deployments and rewriting rows there is precisely what that guard exists to
#: prevent. `0004` left `delivery_state` without a CHECK for its own reasons, so
#: the column happily holds both spellings and only this table has to know.
#:
#: Exhaustive rather than a legacy-only overlay: `get`'s default then carries the
#: unrecognised case too, and mypy keeps the values inside the Literal without a
#: cast.
_DELIVERY_STATE_BY_STORED: dict[str, DeliveryState] = {
    "unknown": "unknown",
    "manual": "manual",
    "relay_sent": "relay_sent",
    "relay_failed": "relay_failed",
    "sent": "relay_sent",
    "failed": "relay_failed",
}


def delivery_state_from_row(stored: str) -> DeliveryState:
    """The persisted spelling, normalised to the current vocabulary.

    An unrecognised value reads `unknown` rather than being passed through: the
    column carries no CHECK, so one is genuinely possible, and "we don't know"
    is the honest reading of it.
    """

    return _DELIVERY_STATE_BY_STORED.get(stored, "unknown")


#: A closed vocabulary, never the mail server's own text. A persisted error is
#: the same "nothing unexpected reaches an archive" problem as the audit trail,
#: with a longer retention. Mirrors `auth.mail.DeliveryError`.
DeliveryErrorCode = Literal[
    "connect_failed",
    "tls_failed",
    "auth_failed",
    "recipient_refused",
    "sender_refused",
    "timeout",
    "header_rejected",
    "server_error",
    "unknown",
]

#: Why a live-invite operation was refused. The API widens this by one value
#: (`expired_beyond_extension`, a policy decision the repository does not make)
#: by composing on top of it — so the two vocabularies cannot drift apart.
InviteNotLiveReason = Literal["accepted", "revoked", "superseded"]
OAuthProvider = Literal["google", "github"]
#: What a personal access token may be granted (§4.10). Declared here because
#: storage persists it; ``ghsci.auth.tokens.TOKEN_SCOPES`` is the ordered list.
AccessTokenScope = Literal["projects:read", "workflows:run"]

#: ``auth_meta`` keys with defined semantics (§4.0, §12).
META_ACTIVATION = "activation"
META_SESSION_GENERATION = "session_generation"


class AuthUser(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: AuthUserId
    email: str
    email_normalized: str
    email_verified: bool
    display_name: str | None = None
    password_hash: str | None = None
    role: UserRole
    status: UserStatus
    created_at: datetime
    password_changed_at: datetime | None = None
    last_login_at: datetime | None = None
    ui_language: str | None = None
    """The app language the user chose (a ``ghsci.i18n.languages`` tag); None
    follows the browser."""


class AuthInvite(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: AuthInviteId
    email_normalized: str
    role: UserRole
    purpose: InvitePurpose
    invited_by: AuthUserId | None = None
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None = None
    revoked_at: datetime | None = None
    accepted_user_id: AuthUserId | None = None

    # --- delivery, per CURRENT token -----------------------------------
    #
    # All four reset on rotation: a resend mints a new credential, and what
    # happened to the previous one says nothing about this one. The count that
    # spans rotations is `rotation_count`.
    delivery_state: DeliveryState = "unknown"
    #: NULL means nothing has been attempted for the current token. This is the
    #: discriminator — never a zero count, which rotation also produces.
    delivery_last_attempt_at: datetime | None = None
    delivery_error: DeliveryErrorCode | None = None
    #: When the token was last rotated. Redemption by id (the OAuth path)
    #: compares the flow's start against this, so a flow begun with a
    #: superseded token cannot complete.
    rotated_at: datetime | None = None
    #: Monotonic, so it doubles as the compare-and-swap version protecting
    #: concurrent resends and overtaken deliveries from each other.
    rotation_count: int = 0


#: Live confirmation links one address may hold at once (§4.5).
MAX_LIVE_PENDING_SIGNUPS = 3


@dataclass(frozen=True)
class PendingSignup:
    """A create-account request awaiting its emailed confirmation click.

    Holds hashes only: the password's Argon2id hash and the token's digest.
    ``invite_id`` is the one approval this sign-up may redeem.
    """

    id: str
    email_normalized: str
    invite_id: AuthInviteId
    password_hash: str
    token_hash: str
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None


AccessRequestStatus = Literal["pending", "invited", "dismissed"]
AccessRequestAdmission = Literal["stored", "duplicate", "full"]


class AccessRequest(BaseModel):
    """Someone asking for an account (§4.5).

    Identity data, in the identity database: it is an email address a stranger
    typed, and converting it into an invite has to share a transaction with
    invite creation.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    email: str
    email_normalized: str
    note: str | None = None
    status: AccessRequestStatus = "pending"
    created_at: datetime
    handled_by: AuthUserId | None = None
    handled_at: datetime | None = None
    invite_id: AuthInviteId | None = None


#: No `identity_deleted` between `uploads_removed` and `done`: the identity is
#: deleted BY the transition to `done`, inside the transaction that records it.
UserDeletionStage = Literal[
    "frozen",
    "projects_deleted",
    "uploads_removed",
    "done",
    "failed",
]
CapturedProjectState = Literal["pending", "deleted", "failed"]
#: Shared with the project-deletion ledger: `retryable` backs off,
#: `blocked` polls slowly, `terminal` stops.
DeletionErrorCategory = Literal["retryable", "terminal", "blocked"]


class CapturedProject(BaseModel):
    """One project the account owned AT FREEZE TIME.

    Captured before anything is destroyed, because the identity row is the
    enumeration key and the last stage deletes it — after a crash this set is
    the only thing that still knows what the operation was working on.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str
    state: CapturedProjectState = "pending"
    project_deletion_operation_id: str | None = None
    remainder: str | None = None


class UserDeletionOperation(BaseModel):
    """A durable, resumable, UNCANCELLABLE account deletion (§7.2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    target_user_id: AuthUserId
    target_email_hint: str | None = None
    actor_user_id: AuthUserId | None = None
    stage: UserDeletionStage = "frozen"
    resume_stage: UserDeletionStage | None = None
    """Last successfully persisted stage when ``stage='failed'``. A manual
    reopen resumes here instead of replaying already completed destruction."""
    attempts: int = 0
    next_attempt_at: datetime | None = None
    error_category: DeletionErrorCategory | None = None
    error_message: str | None = None
    claim_token: str | None = None
    boot_id: str | None = None
    claimed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None

    @property
    def is_terminal(self) -> bool:
        """Terminal for the automatic reconciler, not for account isolation.

        ``failed`` requires operator intervention but remains an unfinished
        deletion tombstone. Only ``done`` releases the account identity.
        """

        return self.stage in ("done", "failed")


class AuthSession(BaseModel):
    """One session row. ``id_hash`` is the SHA-256 of the cookie value —
    the raw value never exists server-side past the resolving request."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id_hash: str
    user_id: AuthUserId
    state: SessionState
    generation: int
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    absolute_expires_at: datetime
    mfa_verified_at: datetime | None = None
    user_agent_hash: str | None = None
    ip_hash: str | None = None
    revoked_at: datetime | None = None


class PersonalAccessToken(BaseModel):
    """One personal access token's row, without its MAC (§4.10).

    ``public_id`` is the lookup half printed in the token, not a secret. The
    MAC travels only out of ``resolve_access_token``, to be compared in
    constant time; nothing that lists or shows a token has a use for it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    public_id: str
    user_id: AuthUserId
    name: str
    scopes: tuple[AccessTokenScope, ...]
    generation: int
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class OAuthAccount(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: OAuthProvider
    provider_account_id: str
    user_id: AuthUserId
    email_at_link: str
    linked_at: datetime


class OAuthTransaction(BaseModel):
    """One OAuth flow (21_MULTI_USER.md §4.6a) — durable and single-use."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    state_hash: str
    provider: OAuthProvider
    browser_binding_hmac: str
    pkce_verifier: str
    oidc_nonce: str | None = None
    invite_id: AuthInviteId | None = None
    next_path: str | None = None
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None


class TotpCredential(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    user_id: AuthUserId
    secret_ciphertext: bytes
    key_version: str
    confirmed_at: datetime | None = None
    last_used_time_step: int | None = None
    created_at: datetime


class InviteFlow(BaseModel):
    """The one-time probe → OAuth-start handoff record (§4.5)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    invite_id: AuthInviteId
    flow_hmac: str
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None


# --- Typed errors (per 03_STORAGE_ABSTRACTION.md "Typed errors") -----


class UnknownUserError(LookupError):
    code = "user_not_found"


class DuplicateUserError(ValueError):
    """The normalized address already has an account."""

    code = "user_exists"


class UnknownInviteError(LookupError):
    code = "invite_not_found"


class DuplicatePendingInviteError(ValueError):
    """A live (unaccepted, unrevoked, unexpired) invite already exists for
    this address. Expired pending invites do not raise — ``create_invite``
    revokes and replaces them atomically (§4.5)."""

    code = "invite_pending"


class InviteNotLiveError(RuntimeError):
    """A conditional write against an invite matched no row, and the re-read
    inside the same transaction says why.

    Distinct from ``UnknownInviteError`` (the row is absent) because the caller
    renders a different sentence for each state, and from
    ``DuplicatePendingInviteError`` (a *different* row blocks the address).
    """

    code = "invite_not_live"

    def __init__(self, state: InviteNotLiveReason) -> None:
        super().__init__(state)
        self.state = state


class DuplicateAccessTokenError(ValueError):
    """Another token already has this public id. 71 random bits make it a
    once-in-a-universe event; the issuing service draws again."""

    code = "access_token_exists"


class TooManyAccessTokensError(RuntimeError):
    """The account already holds the most live tokens it may (checked inside
    the inserting transaction, so two racing creations cannot both pass)."""

    code = "token_limit_reached"


class UserDeletingError(RuntimeError):
    """A credential was requested for an account that is being deleted.

    Raised INSIDE the transaction that would have issued it, so a login racing
    a freeze cannot slip a session through the gap. Maps to 401 — from the
    caller's side the account is already gone.
    """

    code = "user_deleting"


class LastActiveAdminError(RuntimeError):
    """The transition would leave zero active administrators (§9.4).

    Raised inside the repository's transaction so the guard cannot race:
    without it one PATCH permanently locks every admin surface, and bootstrap
    refuses to help because an admin row still exists."""

    code = "last_active_admin"


class AuthStoreUnavailableError(RuntimeError):
    """The identity database cannot be reached (pool exhausted, file gone,
    disk error). Maps to 503 ``auth_unavailable`` — never a 401: an operator
    must be able to tell "the identity store is down" from "wrong password"
    (§4.2)."""

    code = "auth_unavailable"


# --- Protocol --------------------------------------------------------


class IdentityRepository(Protocol):
    """The identity store's full surface. One implementation (SQLite); the
    contract suite in ``tests/contract/test_identity_repository_contract.py``
    is written against this Protocol so a second adapter inherits it."""

    # -- composition ---------------------------------------------------

    def transaction(self) -> AbstractContextManager[None]:
        """One ``BEGIN IMMEDIATE`` scope; nested repository calls join it.

        For multi-step flows whose steps must commit together — rotate a
        session (issue + delete), redeem an invite + set a password + revoke
        other sessions, promote a role + revoke sessions."""
        ...

    # -- users ----------------------------------------------------------

    def create_user(
        self,
        *,
        user_id: AuthUserId,
        email: str,
        email_normalized: str,
        email_verified: bool,
        display_name: str | None,
        password_hash: str | None,
        role: UserRole,
        created_at: datetime,
    ) -> AuthUser:
        """Insert one user. Raises ``DuplicateUserError`` when the normalized
        address is taken."""
        ...

    def get_user(self, user_id: AuthUserId) -> AuthUser:
        """Fetch one user. Raises ``UnknownUserError``."""
        ...

    def get_user_by_email(self, email_normalized: str) -> AuthUser | None:
        """Lookup by the normalized address — the linking and login key."""
        ...

    def list_users(
        self, *, after: tuple[datetime, str] | None = None, limit: int | None = None
    ) -> list[AuthUser]:
        """Users, newest-first, keyset-paged on ``(created_at, id)``.

        ``limit=None`` returns every row — for the offline ownership audit,
        which must not silently see a truncated installation, and for the
        administration console, which sorts on columns held in other databases
        and so pages the merged result rather than the query. The cap belongs
        to the route.
        """
        ...

    def confirmed_totp_user_ids(self) -> set[AuthUserId]:
        """Every account whose TOTP enrollment is confirmed.

        The set form exists because the per-user read is ``get_totp_credential``,
        which ``SELECT``s ``secret_ciphertext`` to answer a boolean about a
        different column. Asking it once per row would pull every TOTP secret
        in the installation into process memory to render a table.
        """
        ...

    def deletion_stages(self) -> dict[AuthUserId, UserDeletionStage]:
        """The raw stage of every deletion operation that has not reached
        ``done``, keyed by target.

        Returns the stage rather than a boolean because ``is_user_deleting``
        tests ``stage <> 'done'`` — the fail-closed *freeze* predicate, which
        counts ``failed`` as deleting. A console needs to tell a deletion in
        progress from one that is stuck and needs
        ``POST /admin/user-deletions/{id}/resume``.
        """
        ...

    def set_password(
        self, user_id: AuthUserId, password_hash: str, *, changed_at: datetime
    ) -> None:
        """Store a new hash + ``password_changed_at``. Session revocation is
        the caller's job, composed in the same ``transaction()``."""
        ...

    def set_role(self, user_id: AuthUserId, role: UserRole) -> AuthUser:
        """Change role. Demoting the last active admin raises
        ``LastActiveAdminError`` (checked in-transaction)."""
        ...

    def set_status(self, user_id: AuthUserId, status: UserStatus) -> AuthUser:
        """Change status. Disabling the last active admin raises
        ``LastActiveAdminError`` (checked in-transaction)."""
        ...

    def record_login(self, user_id: AuthUserId, at: datetime) -> None: ...

    def set_ui_language(self, user_id: AuthUserId, tag: str | None) -> AuthUser:
        """Save the user's app language; None goes back to the browser's.
        The caller validates ``tag`` against the offered languages."""
        ...

    def count_active_admins(self) -> int:
        """Active administrators — the activation command's precondition and
        the last-admin guard's denominator."""
        ...

    # -- invites ---------------------------------------------------------

    def create_invite(
        self,
        *,
        invite_id: AuthInviteId,
        email_normalized: str,
        token_hash: str,
        role: UserRole,
        purpose: InvitePurpose,
        invited_by: AuthUserId | None,
        created_at: datetime,
        expires_at: datetime,
    ) -> AuthInvite:
        """Insert a pending invite.

        An **expired** live invite for the same address is revoked in the same
        transaction (the §4.5 revoke-and-replace); an **unexpired** one raises
        ``DuplicatePendingInviteError``. ``created_at`` is "now" for the
        expiry comparison."""
        ...

    def get_invite_by_token_hash(self, token_hash: str) -> AuthInvite | None: ...

    def get_invite(self, invite_id: AuthInviteId) -> AuthInvite:
        """Raises ``UnknownInviteError``."""
        ...

    def list_invites(
        self, *, after: tuple[datetime, str] | None = None, limit: int | None = None
    ) -> list[AuthInvite]:
        """Newest-first, keyset-paged on ``(created_at, id)``; hashes never
        leave the DB, so this is metadata only. ``limit=None`` returns all."""
        ...

    def revoke_invite(self, invite_id: AuthInviteId, at: datetime) -> None:
        """Revoke a pending invite. Raises ``UnknownInviteError`` when absent
        or already accepted/revoked."""
        ...

    def redeem_invite(
        self,
        invite_id: AuthInviteId,
        *,
        accepted_user_id: AuthUserId,
        at: datetime,
        flow_started_at: datetime | None = None,
    ) -> bool:
        """Mark redeemed — a conditional write: True when this call won the
        race (row was live and unexpired), False otherwise. User creation or
        password reset composes around it in one ``transaction()`` (§4.5).

        ``flow_started_at`` binds the redemption to the token generation the
        flow began with: the row is refused when it was rotated at or after
        that instant. It exists because this method authorises **by id**, and
        rotation leaves the id intact — so an OAuth flow started with a
        superseded link would otherwise still complete. Deleting the flow rows
        on rotate does not cover it: ``OAuthService.callback`` consumes and
        commits the transaction row *before* the provider round trip, so during
        that window the invite id lives only in a Python variable.

        ``None`` means **"no flow to bind to; the resolution itself is the
        binding"** — the password path re-resolves by token hash inside its own
        transaction, so rotation already kills the old link there. It does not
        mean "now", and passing ``utcnow()`` from that caller would be a
        different (and wrong) statement.
        """
        ...

    def rotate_invite_token(
        self,
        invite_id: AuthInviteId,
        *,
        token_hash: str,
        expires_at: datetime,
        at: datetime,
        expected_rotation_count: int,
    ) -> None:
        """Mint a new credential on the existing row — what "resend" is.

        The raw token is unrecoverable (only its SHA-256 is stored), so
        resending the *same* link is impossible by construction. Rotating in
        place is also the right model on its merits: the row's identity is
        pointed at by ``auth_access_request.invite_id`` and its ``created_at``
        is the keyset cursor, both of which revoke-and-create would destroy.

        ``expected_rotation_count`` must come from a read in a **different,
        already-committed transaction** (the route's admission ``get_invite``).
        Reading it inside this one would be tautological: ``atomic()`` is
        ``BEGIN IMMEDIATE``, so nothing can commit in between and the predicate
        would always hold. The loser of two concurrent resends gets
        ``InviteNotLiveError("superseded")`` instead of silently walking away
        with a URL the winner has already invalidated.

        Raises ``UnknownInviteError`` when the row is gone, otherwise
        ``InviteNotLiveError``. Deliberately has **no** ``expires_at``
        condition: resending an expired invite is the point. The lifetime cap
        is a route decision — the repository has no settings.
        """
        ...

    def begin_invite_delivery(
        self, invite_id: AuthInviteId, *, at: datetime
    ) -> int | None:
        """Stamp "an attempt starts now" and return the row's rotation count.

        Written *before* the send, not only after, so that ``unknown`` is a
        reachable and meaningful state: with ``delivery_last_attempt_at`` set
        it means "in flight, outcome unrecorded" (the process died between the
        two writes); NULL means "nothing attempted for this token". Recorded
        only afterwards, those two are indistinguishable.

        The returned count is what ``record_invite_delivery`` compares against.
        ``None`` means the row is gone — defensive, and unreachable today since
        delivery follows creation or rotation immediately. A caller that gets
        it must **skip** the record rather than writing unconditionally, which
        would clobber a live newer attempt.

        No compare-and-swap here, unlike ``record``: this reads inside the same
        ``BEGIN IMMEDIATE`` that writes, so a guard would be tautological.
        """
        ...

    def record_invite_delivery(
        self,
        invite_id: AuthInviteId,
        *,
        state: DeliveryState,
        error: DeliveryErrorCode | None,
        expected_rotation_count: int,
    ) -> None:
        """Stamp the outcome, unless a newer token has overtaken this attempt.

        Silent when nothing matched: "a newer rotation already spoke" and "the
        row is gone" are both non-fatal here — the mail either went or did not,
        and neither the invite nor the request that created it should fail over
        the bookkeeping.
        """
        ...

    def sweep_invites(self, *, expired_before: datetime) -> int:
        """Retention: drop unaccepted invites past their expiry.

        Accepted rows stay — ``invited_by`` + ``created_at`` records who
        vouched for whom. Separate from ``sweep_expired``, which handles the
        short-lived flow rows.
        """
        ...

    # -- public access requests -----------------------------------------

    def admit_access_request(
        self, request: AccessRequest, *, max_pending: int
    ) -> AccessRequestAdmission:
        """Atomically deduplicate, enforce queue capacity, and insert.

        The capacity decision and write share one ``BEGIN IMMEDIATE`` scope,
        so concurrent distinct addresses cannot all observe the same free
        slot. The public API deliberately maps every outcome to the same 202.
        """
        ...

    # -- sessions --------------------------------------------------------

    def issue_session(self, session: AuthSession) -> None: ...

    def resolve_session(self, id_hash: str) -> tuple[AuthSession, AuthUser] | None:
        """The hot-path join, one indexed read. Returns the raw pair —
        expiry/state/generation/status policy lives in ``auth/sessions.py``
        so it is unit-testable without a database."""
        ...

    def touch_session(
        self, id_hash: str, *, last_used_at: datetime, expires_at: datetime
    ) -> None:
        """The coarse ≥15 min idle refresh (§4.2)."""
        ...

    def record_mfa_verified(self, id_hash: str, at: datetime) -> None:
        """Refresh ``mfa_verified_at`` on an already-active session — the
        recent-MFA re-verification path (§4.9)."""
        ...

    def revoke_session(self, id_hash: str, at: datetime) -> None: ...

    def revoke_sessions_for_user(
        self,
        user_id: AuthUserId,
        at: datetime,
        *,
        except_id_hash: str | None = None,
    ) -> int:
        """Revoke all of a user's live sessions (password change, disable,
        role change — §4.8/§4.9), optionally sparing the current one."""
        ...

    def delete_session(self, id_hash: str) -> None:
        """Physical delete — the rotation path discards the old row entirely."""
        ...

    def sweep_expired(self, now: datetime) -> int:
        """Delete expired/consumed sessions, OAuth transactions and invite
        flows and pending sign-ups. Runs on the periodic loop; returns rows removed."""
        ...

    # -- personal access tokens (§4.10) ----------------------------------

    def create_access_token(
        self, token: PersonalAccessToken, *, secret_hmac: str, max_live: int
    ) -> None:
        """Insert one token. Inside one transaction: refuses an account being
        deleted (``UserDeletingError``, like ``issue_session``), and one that
        already holds ``max_live`` tokens unrevoked and unexpired at
        ``token.created_at`` (``TooManyAccessTokensError``). A public id in
        use raises ``DuplicateAccessTokenError``."""
        ...

    def resolve_access_token(
        self, public_id: str
    ) -> tuple[PersonalAccessToken, str, AuthUser] | None:
        """The hot-path join, one indexed read: the token, its stored MAC and
        its owner. Revoked and expired rows are returned too — the policy and
        the reason it is refused live in ``auth/tokens.py``."""
        ...

    def list_access_tokens(
        self, user_id: AuthUserId, *, include_revoked: bool = False
    ) -> list[PersonalAccessToken]:
        """The account's tokens that are not revoked (expired ones included,
        until the sweep), newest first. ``include_revoked`` adds the revoked
        ones the sweep has not removed yet: the data export lists everything
        the store holds about the account."""
        ...

    def touch_access_token(
        self, token_id: str, *, at: datetime, stale_before: datetime
    ) -> bool:
        """Stamp ``last_used_at`` — a conditional write, only when the stored
        stamp is absent or older than ``stale_before``. True when it wrote."""
        ...

    def revoke_access_token(
        self, user_id: AuthUserId, token_id: str, *, at: datetime
    ) -> bool:
        """Revoke one of ``user_id``'s tokens. True when this call revoked it;
        False for another account's token, an unknown one or one already
        revoked — the caller cannot tell them apart."""
        ...

    def revoke_access_tokens_for_user(
        self, user_id: AuthUserId, *, at: datetime
    ) -> int:
        """Revoke all of the account's live tokens (disable, password change,
        recovery, deletion)."""
        ...

    def sweep_access_tokens(self, *, ended_before: datetime) -> int:
        """Retention: drop tokens revoked or expired before ``ended_before``."""
        ...

    # -- OAuth accounts --------------------------------------------------

    def get_oauth_account(
        self, provider: OAuthProvider, provider_account_id: str
    ) -> OAuthAccount | None: ...

    def link_oauth_account(self, account: OAuthAccount) -> None: ...

    def list_oauth_accounts_for_user(
        self, user_id: AuthUserId
    ) -> list[OAuthAccount]: ...

    # -- OAuth transactions (§4.6a) --------------------------------------

    def create_oauth_transaction(self, txn: OAuthTransaction) -> None: ...

    def consume_oauth_transaction(
        self, state_hash: str, *, now: datetime
    ) -> OAuthTransaction | None:
        """Atomically consume: one winner even under replay. Returns the row
        when this call consumed it (was unconsumed and unexpired), else
        ``None`` — regardless of why (unknown, expired, replayed), so the
        caller's failure mode is uniform."""
        ...

    # -- TOTP + recovery codes (§4.9) ------------------------------------

    def get_totp_credential(self, user_id: AuthUserId) -> TotpCredential | None: ...

    def upsert_totp_credential(
        self,
        *,
        user_id: AuthUserId,
        secret_ciphertext: bytes,
        key_version: str,
        created_at: datetime,
    ) -> None:
        """Create or replace the (unconfirmed) credential — re-enrollment
        before confirmation is a fresh QR, not an error."""
        ...

    def reseal_totp_credential(
        self, user_id: AuthUserId, *, secret_ciphertext: bytes, key_version: str
    ) -> None:
        """Replace the ciphertext and its key version only: confirmation and
        the replay guard stay as they are (key rotation, binding)."""
        ...

    def list_totp_credentials(self) -> list[TotpCredential]:
        """Every credential, for the startup re-seal (``rewrap_unbound``)."""
        ...

    def confirm_totp(self, user_id: AuthUserId, at: datetime) -> None: ...

    def claim_totp_time_step(self, user_id: AuthUserId, step: int) -> bool:
        """Record ``step`` as used iff it is newer than the last accepted one
        — the transactional same-code replay guard. True when claimed."""
        ...

    def replace_recovery_codes(
        self,
        user_id: AuthUserId,
        codes: list[tuple[str, str]],
        *,
        created_at: datetime,
    ) -> None:
        """Replace the full set; ``codes`` is ``(id, code_hash)`` pairs."""
        ...

    def redeem_recovery_code(
        self, user_id: AuthUserId, code_hash: str, at: datetime
    ) -> bool:
        """Single-use redemption — conditional write, True when this call won."""
        ...

    # -- invite flows (§4.5) ---------------------------------------------

    def create_invite_flow(self, flow: InviteFlow) -> None: ...

    def consume_invite_flow(self, flow_id: str, *, now: datetime) -> InviteFlow | None:
        """Atomically consume, same contract as the OAuth transaction."""
        ...

    # -- pending sign-ups (approved-emails create-account) ---------------

    def add_pending_signup(self, signup: PendingSignup) -> None:
        """Store this sign-up beside the address's other live ones, keeping at
        most ``MAX_LIVE_PENDING_SIGNUPS``: past it the oldest is deleted, in
        the same transaction. Older links keep working, so a request typed by
        someone else does not kill the colleague's link."""
        ...

    def get_pending_signup_by_token_hash(
        self, token_hash: str
    ) -> PendingSignup | None: ...

    def consume_pending_signup(self, signup_id: str, *, at: datetime) -> bool:
        """True iff this call consumed it (exactly one racing caller wins).
        The winner also consumes every other unconsumed sign-up for the same
        address, in the same transaction: one confirm cancels the rest."""
        ...

    # -- what an account can download about itself -----------------------
    #
    # Read-only and per person, for `GET /auth/me/export`. Every row a list
    # returns is one this store still holds — revoked and spent ones included,
    # until the sweep removes them — because that is what a copy of "what the
    # app holds about me" has to show.

    def list_sessions_for_user(self, user_id: AuthUserId) -> list[AuthSession]:
        """Every session row for ``user_id``, newest first."""
        ...

    def list_invites_issued_by(self, user_id: AuthUserId) -> list[AuthInvite]:
        """Invitations this account sent, newest first."""
        ...

    def list_invites_for_email(self, email_normalized: str) -> list[AuthInvite]:
        """Invitations addressed to ``email_normalized``, newest first."""
        ...

    def list_access_requests_for_email(
        self, email_normalized: str
    ) -> list[AccessRequest]:
        """Access requests made from ``email_normalized``, newest first."""
        ...

    def handle_access_request(
        self,
        request_id: str,
        *,
        status: AccessRequestStatus,
        handled_by: AuthUserId | None,
        at: datetime,
        invite_id: AuthInviteId | None = None,
    ) -> bool:
        """Move a PENDING request to a terminal state. False if it was not
        pending (two administrators acting at once: the loser is told)."""
        ...

    def count_unused_recovery_codes(self, user_id: AuthUserId) -> int:
        """How many recovery codes remain. A count: the hashes stay here."""
        ...

    # -- meta (§4.0, §12) -------------------------------------------------

    def get_meta(self, key: str) -> str | None: ...

    def set_meta(self, key: str, value: str, *, at: datetime) -> None: ...

    def current_generation(self) -> int:
        """The store-wide session generation (``auth_meta``), 1 when unset."""
        ...

    def bump_generation(self, *, at: datetime) -> int:
        """Increment and return — the restore command's kill switch for every
        pre-restore session (§12)."""
        ...
