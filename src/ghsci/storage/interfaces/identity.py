"""``IdentityRepository`` port — users, invites, sessions, OAuth, TOTP.

Implemented by ``storage/sqlite/repositories/identity.py`` over
``data/auth.sqlite`` (21_MULTI_USER.md §7; ADR 0004). Mirrors the
``project_config`` port's shape: frozen pydantic DTOs, typed errors carrying a
stable ``code``, one Protocol.

Secrets never cross this boundary raw. Callers pass session ids, invite
tokens and recovery codes **already hashed** (SHA-256), browser bindings
already HMAC'd, and TOTP secrets already AEAD-encrypted — the repository
stores and compares opaque values. The one plaintext-adjacent field is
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

from collections.abc import Iterator
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import AuthInviteId, AuthUserId

UserRole = Literal["admin", "member"]
UserStatus = Literal["active", "disabled"]
SessionState = Literal["active", "pending_mfa"]
InvitePurpose = Literal["invite", "account_recovery"]
OAuthProvider = Literal["google", "github"]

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

    def count_active_admins(self) -> int:
        """Active administrators — the activation command's precondition and
        the last-admin guard's denominator."""
        ...

    def delete_user(self, user_id: AuthUserId) -> None:
        """Delete the row; sessions, OAuth links, TOTP and recovery codes go
        with it (``ON DELETE CASCADE``). The owns-projects refusal happens in
        the admin service — projects live in another store. Raises
        ``UnknownUserError``; ``LastActiveAdminError`` for the last admin."""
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
    ) -> bool:
        """Mark redeemed — a conditional write: True when this call won the
        race (row was live and unexpired), False otherwise. User creation or
        password reset composes around it in one ``transaction()`` (§4.5)."""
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

    def set_session_state(
        self,
        id_hash: str,
        *,
        state: SessionState,
        mfa_verified_at: datetime | None,
    ) -> None: ...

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
        flows. Runs on the periodic loop; returns rows removed."""
        ...

    # -- OAuth accounts --------------------------------------------------

    def get_oauth_account(
        self, provider: OAuthProvider, provider_account_id: str
    ) -> OAuthAccount | None: ...

    def link_oauth_account(self, account: OAuthAccount) -> None: ...

    def list_oauth_accounts_for_user(
        self, user_id: AuthUserId
    ) -> list[OAuthAccount]: ...

    def count_auth_methods(self, user_id: AuthUserId) -> int:
        """Password (if set) + linked providers — the "removing the last
        authentication method is refused" denominator (§4.7)."""
        ...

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

    def confirm_totp(self, user_id: AuthUserId, at: datetime) -> None: ...

    def claim_totp_time_step(self, user_id: AuthUserId, step: int) -> bool:
        """Record ``step`` as used iff it is newer than the last accepted one
        — the transactional same-code replay guard. True when claimed."""
        ...

    def delete_totp_credential(self, user_id: AuthUserId) -> None: ...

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


def iter_dto_types() -> Iterator[type[BaseModel]]:
    """Every DTO in this port — the contract suite iterates them to assert
    frozen-ness and ``extra='forbid'`` once, rather than per-model."""

    yield from (
        AuthUser,
        AuthInvite,
        AccessRequest,
        AuthSession,
        OAuthAccount,
        OAuthTransaction,
        TotpCredential,
        InviteFlow,
    )
