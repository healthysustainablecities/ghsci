"""SQLite-backed ``IdentityRepository`` over ``data/auth.sqlite``.

The only new module allowed to import ``sqlite3`` (TID251 exemption covers
``storage/sqlite/**``). Follows ``repositories/project_config.py``: `_serde`
for canonical encodings, ``transaction.atomic`` for write scopes, row→DTO
converters at the bottom.

Every race-sensitive transition is a **conditional write decided by row
count** under ``BEGIN IMMEDIATE`` — invite redemption, transaction/flow
consumption, recovery-code redemption, TOTP time-step claims, the last-admin
guard, access-token revocation and its throttled last-use stamp. Two racing
requests get exactly one winner; nobody read-then-writes.
"""

from __future__ import annotations

import sqlite3
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from ghsci.storage.ids import AuthInviteId, AuthUserId
from ghsci.storage.interfaces.identity import (
    MAX_LIVE_PENDING_SIGNUPS,
    META_SESSION_GENERATION,
    AccessRequest,
    AccessRequestAdmission,
    AccessRequestStatus,
    AuthInvite,
    AuthSession,
    AuthUser,
    CapturedProject,
    CapturedProjectState,
    DeletionErrorCategory,
    DeliveryErrorCode,
    DeliveryState,
    DuplicateAccessTokenError,
    DuplicatePendingInviteError,
    DuplicateUserError,
    InviteFlow,
    InviteNotLiveError,
    InvitePurpose,
    LastActiveAdminError,
    OAuthAccount,
    OAuthProvider,
    OAuthTransaction,
    PendingSignup,
    PersonalAccessToken,
    TooManyAccessTokensError,
    TotpCredential,
    UnknownInviteError,
    UnknownUserError,
    UserDeletingError,
    UserDeletionOperation,
    UserDeletionStage,
    UserRole,
    UserStatus,
    delivery_state_from_row,
)
from ghsci.storage.sqlite._serde import (
    from_json_text,
    from_timestamp_text,
    require_bool,
    require_timestamp,
    to_bool_int,
    to_json_text,
    to_timestamp_text,
    to_uuid_text,
)
from ghsci.storage.sqlite.transaction import atomic, execute, fetch_all, fetch_one

_USER_COLUMNS = (
    "id, email, email_normalized, email_verified, display_name, password_hash, "
    "role, status, created_at, password_changed_at, last_login_at, ui_language"
)
#: ``token_hash`` is absent on purpose — a guard, not an oversight. Nothing
#: that lists or shows an invite has any use for the credential.
_INVITE_COLUMNS = (
    "id, email_normalized, role, purpose, invited_by, created_at, expires_at, "
    "accepted_at, revoked_at, accepted_user_id, delivery_state, "
    "delivery_last_attempt_at, delivery_error, rotated_at, rotation_count"
)
_USER_DELETION_COLUMNS = (
    "id, target_user_id, target_email_hint, actor_user_id, stage, resume_stage, "
    "attempts, next_attempt_at, error_category, error_message, claim_token, "
    "boot_id, claimed_at, created_at, updated_at"
)
_ACCESS_REQUEST_COLUMNS = (
    "id, email, email_normalized, note, status, created_at, handled_by, "
    "handled_at, invite_id"
)
_SESSION_COLUMNS = (
    "id, user_id, state, generation, created_at, last_used_at, expires_at, "
    "absolute_expires_at, mfa_verified_at, user_agent_hash, ip_hash, revoked_at"
)
#: ``secret_hmac`` is absent, as ``token_hash`` is from the invite columns:
#: only ``resolve_access_token`` selects it, to hand it to the comparison.
_ACCESS_TOKEN_COLUMNS = (
    "id, public_id, user_id, name, scopes, generation, created_at, expires_at, "  # noqa: S105 - column names
    "last_used_at, revoked_at"
)
_TXN_COLUMNS = (
    "state_hash, provider, browser_binding_hmac, pkce_verifier, oidc_nonce, "
    "invite_id, next_path, created_at, expires_at, consumed_at"
)


class SqliteIdentityRepository:
    """The identity adapter. One instance per checked-out pool connection."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    # --- composition -------------------------------------------------

    def transaction(self) -> AbstractContextManager[None]:
        return atomic(self._con)

    # --- users -------------------------------------------------------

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
        with atomic(self._con):
            try:
                self._con.execute(
                    "INSERT INTO auth_user (id, email, email_normalized, "
                    "email_verified, display_name, password_hash, role, status, "
                    "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                    (
                        to_uuid_text(user_id),
                        email,
                        email_normalized,
                        to_bool_int(email_verified),
                        display_name,
                        password_hash,
                        role,
                        to_timestamp_text(created_at),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                # SQLite names the columns, not the index, in the message.
                if "auth_user.email_normalized" in str(exc):
                    raise DuplicateUserError(email_normalized) from exc
                raise
        return self.get_user(user_id)

    def get_user(self, user_id: AuthUserId) -> AuthUser:
        row = fetch_one(
            self._con,
            f"SELECT {_USER_COLUMNS} FROM auth_user WHERE id = ?",
            (to_uuid_text(user_id),),
        )
        if row is None:
            raise UnknownUserError(str(user_id))
        return _to_user(row)

    def get_user_by_email(self, email_normalized: str) -> AuthUser | None:
        row = fetch_one(
            self._con,
            f"SELECT {_USER_COLUMNS} FROM auth_user WHERE email_normalized = ?",
            (email_normalized,),
        )
        return None if row is None else _to_user(row)

    def list_users(
        self, *, after: tuple[datetime, str] | None = None, limit: int | None = None
    ) -> list[AuthUser]:
        """Newest first, keyset-paged on ``(created_at, id)``.

        Same shape as the access-request queue, and for the same reason: the id
        breaks ties two rows can share, and an offset cursor would skip or
        repeat as accounts are created and deleted under the reader.

        ``limit=None`` means every row. Two callers want that: the offline
        ownership audit, which must not silently see a truncated installation,
        and the administration console, which sorts its table on columns that
        do not live in this database — project counts and storage bytes — and
        therefore pages the merged result rather than the query.

        The cap belongs to the route either way. A repository that silently
        truncated would make the audit wrong, and the console's summary wrong,
        without ever saying so.
        """

        where, params = _keyset_before(after)
        rows = fetch_all(
            self._con,
            f"SELECT {_USER_COLUMNS} FROM auth_user {where} "
            f"ORDER BY created_at DESC, id DESC{_limit_clause(limit)}",
            tuple(params if limit is None else [*params, limit]),
        )
        return [_to_user(row) for row in rows]

    def confirmed_totp_user_ids(self) -> set[AuthUserId]:
        """Every account whose TOTP enrollment is confirmed.

        One query for the whole table. The per-user read is
        ``get_totp_credential``, which selects ``secret_ciphertext`` to answer
        a boolean about ``confirmed_at`` — calling it per row to render the
        administration console would pull every TOTP secret in the
        installation into process memory.
        """

        rows = fetch_all(
            self._con,
            "SELECT user_id FROM auth_totp_credential WHERE confirmed_at IS NOT NULL",
        )
        return {AuthUserId(UUID(row["user_id"])) for row in rows}

    def deletion_stages(self) -> dict[AuthUserId, UserDeletionStage]:
        """The stage of every deletion that has not reached ``done``.

        The stage, not a boolean: ``is_user_deleting`` tests ``stage <> 'done'``
        because it is the fail-closed freeze predicate, which counts ``failed``
        as deleting. A console has to tell a deletion in progress from one that
        is stuck and needs an administrator to resume it.
        """

        rows = fetch_all(
            self._con,
            "SELECT target_user_id, stage FROM auth_user_deletion_operation "
            "WHERE stage <> 'done'",
        )
        return {AuthUserId(UUID(row["target_user_id"])): row["stage"] for row in rows}

    def set_password(
        self, user_id: AuthUserId, password_hash: str, *, changed_at: datetime
    ) -> None:
        with atomic(self._con):
            self._guard_user_not_deleting(user_id)
            changed = execute(
                self._con,
                "UPDATE auth_user SET password_hash = ?, password_changed_at = ? "
                "WHERE id = ?",
                (password_hash, to_timestamp_text(changed_at), to_uuid_text(user_id)),
            )
            if changed == 0:
                raise UnknownUserError(str(user_id))

    def set_role(self, user_id: AuthUserId, role: UserRole) -> AuthUser:
        with atomic(self._con):
            if role == "member":
                self._guard_last_active_admin(user_id)
            changed = execute(
                self._con,
                "UPDATE auth_user SET role = ? WHERE id = ?",
                (role, to_uuid_text(user_id)),
            )
            if changed == 0:
                raise UnknownUserError(str(user_id))
        return self.get_user(user_id)

    def set_status(self, user_id: AuthUserId, status: UserStatus) -> AuthUser:
        with atomic(self._con):
            if status == "disabled":
                self._guard_last_active_admin(user_id)
            else:
                self._guard_user_not_deleting(user_id)
            changed = execute(
                self._con,
                "UPDATE auth_user SET status = ? WHERE id = ?",
                (status, to_uuid_text(user_id)),
            )
            if changed == 0:
                raise UnknownUserError(str(user_id))
        return self.get_user(user_id)

    def set_ui_language(self, user_id: AuthUserId, tag: str | None) -> AuthUser:
        with atomic(self._con):
            self._guard_user_not_deleting(user_id)
            changed = execute(
                self._con,
                "UPDATE auth_user SET ui_language = ? WHERE id = ?",
                (tag, to_uuid_text(user_id)),
            )
            if changed == 0:
                raise UnknownUserError(str(user_id))
        return self.get_user(user_id)

    def record_login(self, user_id: AuthUserId, at: datetime) -> None:
        execute(
            self._con,
            "UPDATE auth_user SET last_login_at = ? WHERE id = ?",
            (to_timestamp_text(at), to_uuid_text(user_id)),
        )

    def count_active_admins(self) -> int:
        row = fetch_one(
            self._con,
            "SELECT COUNT(*) AS n FROM auth_user "
            "WHERE role = 'admin' AND status = 'active'",
        )
        return int(row["n"]) if row is not None else 0

    def _guard_last_active_admin(self, user_id: AuthUserId) -> None:
        """Inside a transaction: raise if ``user_id`` is the ONLY active admin.

        Called before demote/disable — a no-op when the target is not
        an active admin, so member operations never pay the count."""

        row = fetch_one(
            self._con,
            "SELECT role, status FROM auth_user WHERE id = ?",
            (to_uuid_text(user_id),),
        )
        if row is None or row["role"] != "admin" or row["status"] != "active":
            return
        others = fetch_one(
            self._con,
            "SELECT COUNT(*) AS n FROM auth_user "
            "WHERE role = 'admin' AND status = 'active' AND id <> ?",
            (to_uuid_text(user_id),),
        )
        if others is None or int(others["n"]) == 0:
            raise LastActiveAdminError(str(user_id))

    def _guard_user_not_deleting(self, user_id: AuthUserId) -> None:
        if self.is_user_deleting(user_id):
            raise UserDeletingError(str(user_id))

    def _guard_email_not_deleting(self, email_normalized: str) -> None:
        row = fetch_one(
            self._con,
            "SELECT u.id FROM auth_user AS u "
            "JOIN auth_user_deletion_operation AS d ON d.target_user_id = u.id "
            "WHERE u.email_normalized = ? AND d.stage <> 'done' LIMIT 1",
            (email_normalized,),
        )
        if row is not None:
            raise UserDeletingError(str(row["id"]))

    # --- invites -----------------------------------------------------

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
        now_text = to_timestamp_text(created_at)
        with atomic(self._con):
            self._guard_email_not_deleting(email_normalized)
            # §4.5 revoke-and-replace: an EXPIRED live invite must not block
            # its address. Fixed-width timestamps make `<=` chronological.
            execute(
                self._con,
                "UPDATE auth_invite SET revoked_at = ? WHERE email_normalized = ? "
                "AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at <= ?",
                (now_text, email_normalized, now_text),
            )
            try:
                self._con.execute(
                    "INSERT INTO auth_invite (id, email_normalized, token_hash, "
                    "role, purpose, invited_by, created_at, expires_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        to_uuid_text(invite_id),
                        email_normalized,
                        token_hash,
                        role,
                        purpose,
                        to_uuid_text(invited_by),
                        now_text,
                        to_timestamp_text(expires_at),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                # The partial unique index reports its column, not its name.
                if "auth_invite.email_normalized" in str(exc):
                    raise DuplicatePendingInviteError(email_normalized) from exc
                raise
        return self.get_invite(invite_id)

    def get_invite_by_token_hash(self, token_hash: str) -> AuthInvite | None:
        row = fetch_one(
            self._con,
            f"SELECT {_INVITE_COLUMNS} FROM auth_invite WHERE token_hash = ?",
            (token_hash,),
        )
        return None if row is None else _to_invite(row)

    def get_invite(self, invite_id: AuthInviteId) -> AuthInvite:
        row = fetch_one(
            self._con,
            f"SELECT {_INVITE_COLUMNS} FROM auth_invite WHERE id = ?",
            (to_uuid_text(invite_id),),
        )
        if row is None:
            raise UnknownInviteError(str(invite_id))
        return _to_invite(row)

    def list_invites(
        self, *, after: tuple[datetime, str] | None = None, limit: int | None = None
    ) -> list[AuthInvite]:
        """Newest first, keyset-paged on ``(created_at, id)``.

        Reissuing is revoke-and-create, so one address accumulates a row per
        attempt — this list grows faster than the user list it describes, which
        is exactly why the route that serves it cannot be unbounded.
        """

        where, params = _keyset_before(after)
        rows = fetch_all(
            self._con,
            f"SELECT {_INVITE_COLUMNS} FROM auth_invite {where} "
            f"ORDER BY created_at DESC, id DESC{_limit_clause(limit)}",
            tuple(params if limit is None else [*params, limit]),
        )
        return [_to_invite(row) for row in rows]

    def revoke_invite(self, invite_id: AuthInviteId, at: datetime) -> None:
        with atomic(self._con):
            changed = execute(
                self._con,
                "UPDATE auth_invite SET revoked_at = ? WHERE id = ? "
                "AND accepted_at IS NULL AND revoked_at IS NULL",
                (to_timestamp_text(at), to_uuid_text(invite_id)),
            )
            if changed == 0:
                raise UnknownInviteError(str(invite_id))

    def redeem_invite(
        self,
        invite_id: AuthInviteId,
        *,
        accepted_user_id: AuthUserId,
        at: datetime,
        flow_started_at: datetime | None = None,
    ) -> bool:
        # This authorises BY ID, and rotation leaves the id intact — so the
        # predicate below is NOT sufficient on its own. What makes it safe is
        # the `rotated_at` term plus the fact that both id-carrying credentials
        # (the invite flow and the OAuth transaction) are destroyed on rotate.
        # A future path that resolves an invite by id without a token-derived
        # credential would silently reopen the hole.
        at_text = to_timestamp_text(at)
        # Through `to_timestamp_text`, never raw: these columns are TEXT and
        # compared as strings, and a bare datetime binds space-separated. `' '`
        # sorts below `'T'`, so a rotated row would compare *greater* than the
        # parameter whatever the real order — the predicate would always be
        # false and every OAuth acceptance of a resent invite would die.
        flow_text = (
            None if flow_started_at is None else to_timestamp_text(flow_started_at)
        )
        with atomic(self._con):
            changed = execute(
                self._con,
                "UPDATE auth_invite SET accepted_at = ?, accepted_user_id = ? "
                "WHERE id = ? AND accepted_at IS NULL AND revoked_at IS NULL "
                "AND expires_at > ? "
                # Strictly `<`: an exact-tie stamp must not fail open. Both
                # sides come from `utcnow()` at microsecond precision, so a tie
                # is unreachable in practice — the predicate should not depend
                # on that.
                "AND (rotated_at IS NULL OR ? IS NULL OR rotated_at < ?)",
                (
                    at_text,
                    to_uuid_text(accepted_user_id),
                    to_uuid_text(invite_id),
                    at_text,
                    flow_text,
                    flow_text,
                ),
            )
            return changed == 1

    def rotate_invite_token(
        self,
        invite_id: AuthInviteId,
        *,
        token_hash: str,
        expires_at: datetime,
        at: datetime,
        expected_rotation_count: int,
    ) -> None:
        at_text = to_timestamp_text(at)
        id_text = to_uuid_text(invite_id)
        with atomic(self._con):
            # All seven assignments together. The delivery block resets because
            # nothing has been attempted for *this* token; leaving
            # `delivery_last_attempt_at` behind would show the previous token's
            # timestamp beside a rotation count that has moved on, and break
            # the NULL discriminator. `created_at` deliberately does not move —
            # it is the keyset cursor.
            changed = execute(
                self._con,
                "UPDATE auth_invite "
                "SET token_hash = ?, expires_at = ?, rotated_at = ?, "
                "rotation_count = rotation_count + 1, "
                "delivery_state = 'unknown', delivery_error = NULL, "
                "delivery_last_attempt_at = NULL "
                "WHERE id = ? AND accepted_at IS NULL AND revoked_at IS NULL "
                "AND rotation_count = ?",
                (
                    token_hash,
                    to_timestamp_text(expires_at),
                    at_text,
                    id_text,
                    expected_rotation_count,
                ),
            )
            if changed == 0:
                # Same transaction, so this re-read reports the state that
                # actually refused the write.
                row = fetch_one(
                    self._con,
                    "SELECT accepted_at, revoked_at FROM auth_invite WHERE id = ?",
                    (id_text,),
                )
                if row is None:
                    raise UnknownInviteError(str(invite_id))
                if row["accepted_at"] is not None:
                    raise InviteNotLiveError("accepted")
                if row["revoked_at"] is not None:
                    raise InviteNotLiveError("revoked")
                # Live, so only the compare-and-swap can have failed: another
                # resend committed between the caller's admission read and now,
                # and its token is the one that works.
                raise InviteNotLiveError("superseded")
            # Both id-carrying credentials for the OLD token. They close the
            # pre-exchange window cheaply, but they are NOT the guarantee —
            # `OAuthService.callback` commits the transaction row before the
            # provider round trip, so mid-exchange the id lives only in a
            # Python variable. `redeem_invite`'s `rotated_at` term is what
            # closes that.
            execute(
                self._con,
                "DELETE FROM auth_invite_flow WHERE invite_id = ?",
                (id_text,),
            )
            execute(
                self._con,
                "DELETE FROM auth_oauth_transaction WHERE invite_id = ?",
                (id_text,),
            )

    def begin_invite_delivery(
        self, invite_id: AuthInviteId, *, at: datetime
    ) -> int | None:
        id_text = to_uuid_text(invite_id)
        with atomic(self._con):
            changed = execute(
                self._con,
                "UPDATE auth_invite "
                "SET delivery_last_attempt_at = ?, delivery_state = 'unknown' "
                "WHERE id = ?",
                (to_timestamp_text(at), id_text),
            )
            if changed == 0:
                return None
            row = fetch_one(
                self._con,
                "SELECT rotation_count FROM auth_invite WHERE id = ?",
                (id_text,),
            )
        return None if row is None else int(row["rotation_count"])

    def record_invite_delivery(
        self,
        invite_id: AuthInviteId,
        *,
        state: DeliveryState,
        error: DeliveryErrorCode | None,
        expected_rotation_count: int,
    ) -> None:
        # The compare-and-swap is on `rotation_count` alone, an integer, and it
        # IS load-bearing here (unlike `begin`'s): the expected value was read
        # in a different, already-committed transaction. A rotates, begins,
        # hangs; B rotates, delivers, stamps `sent`; A must miss.
        #
        # Never pair it with `delivery_last_attempt_at`. Nothing in `src/`
        # registers a datetime adapter, so a raw datetime binds space-separated
        # against a `T`-form column and the guard would match zero rows on
        # every call — silently, since 0 rows is not an error here.
        execute(
            self._con,
            "UPDATE auth_invite SET delivery_state = ?, delivery_error = ? "
            "WHERE id = ? AND rotation_count = ?",
            (
                state,
                error,
                to_uuid_text(invite_id),
                expected_rotation_count,
            ),
        )

    def sweep_invites(self, *, expired_before: datetime) -> int:
        """Retention: drop unaccepted invites past their expiry.

        Accepted rows stay — ``invited_by`` + ``created_at`` is the record of
        who vouched for whom. (Not of who was let in: ``accepted_user_id`` is
        ``ON DELETE SET NULL``, and §7.2 anonymisation blanks the address.)

        Cost, anticipated at ``0002_access_requests.sql:40-43``:
        ``auth_access_request.invite_id`` is ``ON DELETE SET NULL``, so this
        also erases "what happened to my request".
        """

        return execute(
            self._con,
            "DELETE FROM auth_invite WHERE accepted_at IS NULL AND expires_at <= ?",
            (to_timestamp_text(expired_before),),
        )

    # --- sessions ----------------------------------------------------

    # --- access requests (§4.5) ----------------------------------------

    def admit_access_request(
        self, request: AccessRequest, *, max_pending: int
    ) -> AccessRequestAdmission:
        """One serialized admission decision for the unauthenticated queue."""

        if max_pending < 1:
            raise ValueError("max_pending must be positive")
        with atomic(self._con):
            duplicate = fetch_one(
                self._con,
                "SELECT 1 FROM auth_access_request "
                "WHERE email_normalized = ? AND status = 'pending'",
                (request.email_normalized,),
            )
            if duplicate is not None:
                return "duplicate"

            count = fetch_one(
                self._con,
                "SELECT count(*) AS n FROM auth_access_request "
                "WHERE status = 'pending'",
            )
            if count is not None and int(count["n"]) >= max_pending:
                return "full"

            changed = execute(
                self._con,
                "INSERT INTO auth_access_request "
                "(id, email, email_normalized, note, status, created_at) "
                "VALUES (?, ?, ?, ?, 'pending', ?) "
                "ON CONFLICT (email_normalized) WHERE status = 'pending' "
                "DO NOTHING",
                (
                    request.id,
                    request.email,
                    request.email_normalized,
                    request.note,
                    to_timestamp_text(request.created_at),
                ),
            )
            # The partial unique index is a final defensive arbiter. Under the
            # BEGIN IMMEDIATE lock a rival writer cannot reach this point, but
            # retaining ON CONFLICT makes the method safe when composed inside
            # another repository transaction too.
            return "stored" if changed == 1 else "duplicate"

    def get_access_request(self, request_id: str) -> AccessRequest | None:
        row = fetch_one(
            self._con,
            f"SELECT {_ACCESS_REQUEST_COLUMNS} FROM auth_access_request WHERE id = ?",
            (request_id,),
        )
        return None if row is None else _to_access_request(row)

    def list_access_requests(
        self,
        *,
        status: AccessRequestStatus | None = None,
        after: tuple[datetime, str] | None = None,
        limit: int = 50,
    ) -> list[AccessRequest]:
        """Oldest first, keyset-paged on ``(created_at, id)``.

        The id breaks ties: two requests can share a timestamp, and an offset
        cursor would then skip or repeat one as the queue is worked through.
        """

        clauses = []
        params: list[object] = []
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if after is not None:
            clauses.append("(created_at, id) > (?, ?)")
            params.extend([to_timestamp_text(after[0]), after[1]])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        rows = fetch_all(
            self._con,
            f"SELECT {_ACCESS_REQUEST_COLUMNS} FROM auth_access_request {where} "
            "ORDER BY created_at, id LIMIT ?",
            tuple(params),
        )
        return [_to_access_request(row) for row in rows]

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
        pending — which is how two administrators acting at once resolve, with
        the loser told rather than silently overwriting the winner."""

        return (
            execute(
                self._con,
                "UPDATE auth_access_request SET status = ?, handled_by = ?, "
                "handled_at = ?, invite_id = ? "
                "WHERE id = ? AND status = 'pending'",
                (
                    status,
                    None if handled_by is None else str(handled_by),
                    to_timestamp_text(at),
                    None if invite_id is None else str(invite_id),
                    request_id,
                ),
            )
            == 1
        )

    def sweep_access_requests(self, *, handled_before: datetime) -> int:
        """Retention: drop handled rows past their window. Pending rows are
        never swept — an unanswered request is the queue, not litter."""

        return execute(
            self._con,
            "DELETE FROM auth_access_request WHERE status <> 'pending' "
            "AND handled_at IS NOT NULL AND handled_at < ?",
            (to_timestamp_text(handled_before),),
        )

    def anonymize_access_requests_for_email(self, email_normalized: str) -> int:
        """Account deletion (§7.2): the queue keeps its shape, the address goes."""

        return execute(
            self._con,
            "UPDATE auth_access_request SET email = '', email_normalized = ?, "
            "note = NULL WHERE email_normalized = ?",
            # uuid4 deliberate: a tombstone that has to collide with nothing,
            # not a row id — v7 would leak the deletion time into the column.
            (f"deleted:{uuid4()}", email_normalized),
        )

    # --- account deletion (§7.2) ---------------------------------------

    def freeze_user_for_deletion(
        self,
        operation: UserDeletionOperation,
        captured_project_ids: list[str],
        *,
        at: datetime,
    ) -> UserDeletionOperation:
        """ONE auth.sqlite transaction: disable, revoke, capture.

        Everything here lives in this database, so this really is atomic —
        unlike the enumeration that produced ``captured_project_ids``, which
        read the authoritative DuckDB tier and is therefore a *snapshot* taken
        under the exclusive maintenance lease. The caller must not imply
        cross-database atomicity it does not have.

        Live invites are revoked HERE rather than at the end: an
        ``account_recovery`` invite is a credential that would mint a fresh
        admin account at this address halfway through its own deletion.

        ``set_status`` runs first because its last-active-admin guard fires
        NOW, with zero resources destroyed — the identity row itself is only
        deleted at finalization, far too late to be a safe refusal.
        """

        with atomic(self._con):
            existing = self.active_user_deletion(operation.target_user_id)
            if existing is not None:
                return existing
            # Raises LastActiveAdminError before anything is destroyed.
            self.set_status(operation.target_user_id, "disabled")
            self.revoke_sessions_for_user(operation.target_user_id, at=at)
            self.revoke_access_tokens_for_user(operation.target_user_id, at=at)
            execute(
                self._con,
                "UPDATE auth_invite SET revoked_at = ? "
                "WHERE email_normalized = ? AND accepted_at IS NULL "
                "AND revoked_at IS NULL",
                (to_timestamp_text(at), operation.target_email_hint or ""),
            )
            execute(
                self._con,
                f"INSERT INTO auth_user_deletion_operation ({_USER_DELETION_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    operation.id,
                    str(operation.target_user_id),
                    operation.target_email_hint,
                    None
                    if operation.actor_user_id is None
                    else str(operation.actor_user_id),
                    operation.stage,
                    operation.resume_stage,
                    operation.attempts,
                    to_timestamp_text(operation.next_attempt_at),
                    operation.error_category,
                    operation.error_message,
                    operation.claim_token,
                    operation.boot_id,
                    to_timestamp_text(operation.claimed_at),
                    to_timestamp_text(operation.created_at),
                    to_timestamp_text(operation.updated_at),
                ),
            )
            for project_id in captured_project_ids:
                execute(
                    self._con,
                    "INSERT INTO auth_user_deletion_project "
                    "(operation_id, project_id, state, updated_at) "
                    "VALUES (?, ?, 'pending', ?)",
                    (operation.id, project_id, to_timestamp_text(at)),
                )
            return operation

    def get_user_deletion(self, operation_id: str) -> UserDeletionOperation | None:
        row = fetch_one(
            self._con,
            f"SELECT {_USER_DELETION_COLUMNS}, completed_at "
            "FROM auth_user_deletion_operation WHERE id = ?",
            (operation_id,),
        )
        return None if row is None else _to_user_deletion(row)

    def active_user_deletion(self, user_id: AuthUserId) -> UserDeletionOperation | None:
        row = fetch_one(
            self._con,
            f"SELECT {_USER_DELETION_COLUMNS}, completed_at "
            "FROM auth_user_deletion_operation WHERE target_user_id = ? "
            "AND stage <> 'done'",
            (str(user_id),),
        )
        return None if row is None else _to_user_deletion(row)

    def captured_projects(self, operation_id: str) -> list[CapturedProject]:
        rows = fetch_all(
            self._con,
            "SELECT project_id, state, project_deletion_operation_id, remainder "
            "FROM auth_user_deletion_project WHERE operation_id = ? "
            "ORDER BY project_id",
            (operation_id,),
        )
        return [
            CapturedProject(
                project_id=row["project_id"],
                state=row["state"],
                project_deletion_operation_id=row["project_deletion_operation_id"],
                remainder=row["remainder"],
            )
            for row in rows
        ]

    def record_captured_project(
        self,
        operation_id: str,
        project_id: str,
        *,
        state: CapturedProjectState,
        at: datetime,
        project_deletion_operation_id: str | None = None,
        remainder: str | None = None,
    ) -> None:
        execute(
            self._con,
            "UPDATE auth_user_deletion_project SET state = ?, updated_at = ?, "
            "project_deletion_operation_id = COALESCE(?, "
            "project_deletion_operation_id), remainder = ? "
            "WHERE operation_id = ? AND project_id = ?",
            (
                state,
                to_timestamp_text(at),
                project_deletion_operation_id,
                remainder,
                operation_id,
                project_id,
            ),
        )

    def claim_user_deletion(
        self, *, token: str, boot_id: str, now: datetime
    ) -> UserDeletionOperation | None:
        stamp = to_timestamp_text(now)
        with atomic(self._con):
            row = fetch_one(
                self._con,
                f"SELECT {_USER_DELETION_COLUMNS}, completed_at "
                "FROM auth_user_deletion_operation "
                "WHERE stage NOT IN ('done', 'failed') AND claim_token IS NULL "
                "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                "ORDER BY created_at",
                (stamp,),
            )
            if row is None:
                return None
            claimed = execute(
                self._con,
                "UPDATE auth_user_deletion_operation SET claim_token = ?, "
                "boot_id = ?, claimed_at = ? WHERE id = ? AND claim_token IS NULL",
                (token, boot_id, stamp, row["id"]),
            )
            if claimed != 1:
                return None
            return _to_user_deletion(row).model_copy(
                update={"claim_token": token, "boot_id": boot_id, "claimed_at": now}
            )

    def release_user_deletion(self, operation_id: str, *, token: str) -> bool:
        return (
            execute(
                self._con,
                "UPDATE auth_user_deletion_operation SET claim_token = NULL, "
                "boot_id = NULL, claimed_at = NULL WHERE id = ? AND claim_token = ?",
                (operation_id, token),
            )
            == 1
        )

    def clear_stale_user_deletion_claims(self, *, current_boot_id: str) -> int:
        """The NULL arm is not redundant — ``NULL <> 'boot'`` is NULL, not
        true, so a claim with no boot id would wedge its operation forever."""

        return execute(
            self._con,
            "UPDATE auth_user_deletion_operation SET claim_token = NULL, "
            "boot_id = NULL, claimed_at = NULL WHERE claim_token IS NOT NULL "
            "AND (boot_id IS NULL OR boot_id <> ?)",
            (current_boot_id,),
        )

    def advance_user_deletion(
        self, operation_id: str, stage: UserDeletionStage, *, token: str, at: datetime
    ) -> bool:
        stamp = to_timestamp_text(at)
        return (
            execute(
                self._con,
                "UPDATE auth_user_deletion_operation SET stage = ?, attempts = 0, "
                "next_attempt_at = NULL, error_category = NULL, "
                "error_message = NULL, updated_at = ?, "
                "completed_at = CASE WHEN ? = 'done' THEN ? ELSE completed_at END "
                "WHERE id = ? AND claim_token = ?",
                (stage, stamp, stage, stamp, operation_id, token),
            )
            == 1
        )

    def record_user_deletion_failure(
        self,
        operation_id: str,
        *,
        category: DeletionErrorCategory,
        message: str,
        next_attempt_at: datetime | None,
        at: datetime,
        bump_attempts: bool = True,
    ) -> None:
        """``bump_attempts=False`` for ``blocked``: waiting on somebody else's
        workflow is not a failing deletion, and must not walk a healthy
        operation into the terminal cap."""

        with atomic(self._con):
            execute(
                self._con,
                "UPDATE auth_user_deletion_operation SET "
                f"attempts = attempts + {1 if bump_attempts else 0}, "
                "error_category = ?, error_message = ?, next_attempt_at = ?, "
                "updated_at = ? WHERE id = ?",
                (
                    category,
                    message,
                    to_timestamp_text(next_attempt_at),
                    to_timestamp_text(at),
                    operation_id,
                ),
            )
            if category == "terminal":
                execute(
                    self._con,
                    "UPDATE auth_user_deletion_operation SET "
                    "resume_stage = CASE WHEN stage = 'failed' THEN resume_stage "
                    "ELSE stage END, stage = 'failed' "
                    "WHERE id = ?",
                    (operation_id,),
                )

    def finalize_user_deletion(
        self, operation_id: str, *, token: str, at: datetime
    ) -> bool:
        """ONE auth.sqlite transaction: verify, delete the identity, complete.

        The verification reads the PERSISTED per-project state written by the
        reconciler. It must NOT query the control database from in here: that
        would hold an auth.sqlite write transaction while taking a lock in
        another store, which is the lock-order hazard the freeze design also
        avoids.

        The ledger and the identity share this database, so there is no crash
        window between deleting the account and recording that it is gone.
        """

        with atomic(self._con):
            operation = self.get_user_deletion(operation_id)
            if operation is None or operation.claim_token != token:
                return False
            outstanding = fetch_one(
                self._con,
                "SELECT COUNT(*) AS n FROM auth_user_deletion_project "
                "WHERE operation_id = ? AND state <> 'deleted'",
                (operation_id,),
            )
            if outstanding is not None and int(outstanding["n"]):
                return False
            # Access requests for the address survive as anonymized rows: the
            # queue keeps its shape, the address goes. Invites ADDRESSED TO it
            # get the same treatment for the same reason — a spent invite is a
            # record of who vouched for whom, and that record does not need the
            # address to stay legible.
            if operation.target_email_hint:
                self.anonymize_access_requests_for_email(operation.target_email_hint)
                # Spent rows only. A LIVE invite must never be anonymised: it
                # is a credential keyed by that address, it sits inside
                # `ux_auth_invite_pending`, and the accept path builds the new
                # account from `email_normalized` — rewriting the key would
                # mint a user called `deleted:{uuid}`.
                #
                # There cannot BE one here: `freeze_user_for_deletion` revokes
                # them at freeze time (and says why), `_guard_email_not_deleting`
                # blocks new ones for the whole window, and rotation requires
                # `revoked_at IS NULL`. This conjunct is defence in depth, and
                # it is a filter rather than an assertion — so state the other
                # residual too: a live row that somehow existed would be
                # skipped, leaving the real address behind, silently.
                execute(
                    self._con,
                    "UPDATE auth_invite SET email_normalized = ? "
                    "WHERE email_normalized = ? "
                    "AND (accepted_at IS NOT NULL OR revoked_at IS NOT NULL)",
                    # uuid4 deliberate: tombstone, not a row id (see above).
                    (f"deleted:{uuid4()}", operation.target_email_hint),
                )
            # A different set: invites this account ISSUED to other people are
            # retained with invited_by NULL — revoking them would lock out
            # third parties who did nothing wrong. The FK already does this on
            # delete. What survives an anonymised row above is "Y invited
            # <deleted>, accepted by nobody" — `accepted_user_id` is
            # ON DELETE SET NULL. That is the intended trade.
            execute(
                self._con,
                "DELETE FROM auth_user WHERE id = ?",
                (str(operation.target_user_id),),
            )
            stamp = to_timestamp_text(at)
            execute(
                self._con,
                "UPDATE auth_user_deletion_operation SET stage = 'done', "
                "resume_stage = NULL, target_email_hint = NULL, updated_at = ?, "
                "completed_at = ?, claim_token = NULL, boot_id = NULL, "
                "claimed_at = NULL WHERE id = ?",
                (stamp, stamp, operation_id),
            )
            return True

    def reopen_user_deletion(self, operation_id: str, *, at: datetime) -> bool:
        """Clear a terminal failure so the reconciler picks it up again.

        Explicit, because `terminal` stopped retrying for a reason: a permanent
        EACCES does not fix itself, and retrying it forever hides it from the
        person who could. Never reopens a COMPLETED deletion — the identity is
        already gone, and there is nothing to resume.
        """

        return (
            execute(
                self._con,
                "UPDATE auth_user_deletion_operation SET stage = CASE "
                "WHEN stage = 'failed' THEN COALESCE(resume_stage, 'frozen') "
                "ELSE stage END, resume_stage = NULL, "
                "attempts = 0, next_attempt_at = NULL, error_category = NULL, "
                "error_message = NULL, claim_token = NULL, boot_id = NULL, "
                "claimed_at = NULL, updated_at = ? "
                "WHERE id = ? AND stage <> 'done'",
                (to_timestamp_text(at), operation_id),
            )
            == 1
        )

    def is_user_deleting(self, user_id: AuthUserId) -> bool:
        """Read INSIDE a credential-finalizing transaction (§7.2).

        The exclusive maintenance lease drains admitted PROJECT mutations, but
        it does not cover login, an OAuth callback or an invite acceptance —
        those are auth.sqlite operations, and one already in flight could issue
        a session around the freeze. Whichever transaction wins SQLite's write
        serialization wins; one that sees a deletion refuses to issue anything.
        """

        row = fetch_one(
            self._con,
            "SELECT 1 FROM auth_user_deletion_operation "
            "WHERE target_user_id = ? AND stage <> 'done'",
            (str(user_id),),
        )
        return row is not None

    def issue_session(self, session: AuthSession) -> None:
        """Every path that mints a session ends here, so the deletion check
        goes here (§7.2).

        The exclusive maintenance lease drains admitted PROJECT mutations. It
        does not cover a login, an OAuth callback or an invite acceptance
        already in flight — those are auth.sqlite operations, and one could
        otherwise issue a session *around* the freeze. Re-read inside this
        transaction, so whichever side wins SQLite's write serialization wins:
        a transaction that observes a deletion refuses to issue credentials.

        Guarding here rather than at each caller is deliberate — a new
        credential path added later inherits the check instead of having to
        remember it.
        """

        with atomic(self._con):
            self._guard_user_not_deleting(session.user_id)
            self._insert_session(session)

    def _insert_session(self, session: AuthSession) -> None:
        execute(
            self._con,
            f"INSERT INTO auth_session ({_SESSION_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session.id_hash,
                to_uuid_text(session.user_id),
                session.state,
                session.generation,
                to_timestamp_text(session.created_at),
                to_timestamp_text(session.last_used_at),
                to_timestamp_text(session.expires_at),
                to_timestamp_text(session.absolute_expires_at),
                to_timestamp_text(session.mfa_verified_at),
                session.user_agent_hash,
                session.ip_hash,
                to_timestamp_text(session.revoked_at),
            ),
        )

    def resolve_session(self, id_hash: str) -> tuple[AuthSession, AuthUser] | None:
        row = fetch_one(
            self._con,
            "SELECT s.id AS s_id, s.user_id AS s_user_id, s.state AS s_state, "
            "s.generation AS s_generation, s.created_at AS s_created_at, "
            "s.last_used_at AS s_last_used_at, s.expires_at AS s_expires_at, "
            "s.absolute_expires_at AS s_absolute_expires_at, "
            "s.mfa_verified_at AS s_mfa_verified_at, "
            "s.user_agent_hash AS s_user_agent_hash, s.ip_hash AS s_ip_hash, "
            "s.revoked_at AS s_revoked_at, "
            f"{', '.join(f'u.{c.strip()} AS u_{c.strip()}' for c in _USER_COLUMNS.split(','))} "
            "FROM auth_session s JOIN auth_user u ON u.id = s.user_id "
            "WHERE s.id = ?",
            (id_hash,),
        )
        if row is None:
            return None
        return _to_session(row, prefix="s_"), _to_user(row, prefix="u_")

    def touch_session(
        self, id_hash: str, *, last_used_at: datetime, expires_at: datetime
    ) -> None:
        execute(
            self._con,
            "UPDATE auth_session SET last_used_at = ?, expires_at = ? WHERE id = ?",
            (
                to_timestamp_text(last_used_at),
                to_timestamp_text(expires_at),
                id_hash,
            ),
        )

    def record_mfa_verified(self, id_hash: str, at: datetime) -> None:
        execute(
            self._con,
            "UPDATE auth_session SET mfa_verified_at = ? WHERE id = ?",
            (to_timestamp_text(at), id_hash),
        )

    def revoke_session(self, id_hash: str, at: datetime) -> None:
        execute(
            self._con,
            "UPDATE auth_session SET revoked_at = ? WHERE id = ? "
            "AND revoked_at IS NULL",
            (to_timestamp_text(at), id_hash),
        )

    def revoke_sessions_for_user(
        self,
        user_id: AuthUserId,
        at: datetime,
        *,
        except_id_hash: str | None = None,
    ) -> int:
        if except_id_hash is None:
            return execute(
                self._con,
                "UPDATE auth_session SET revoked_at = ? "
                "WHERE user_id = ? AND revoked_at IS NULL",
                (to_timestamp_text(at), to_uuid_text(user_id)),
            )
        return execute(
            self._con,
            "UPDATE auth_session SET revoked_at = ? "
            "WHERE user_id = ? AND revoked_at IS NULL AND id <> ?",
            (to_timestamp_text(at), to_uuid_text(user_id), except_id_hash),
        )

    def delete_session(self, id_hash: str) -> None:
        execute(self._con, "DELETE FROM auth_session WHERE id = ?", (id_hash,))

    def sweep_expired(self, now: datetime) -> int:
        now_text = to_timestamp_text(now)
        removed = 0
        with atomic(self._con):
            removed += execute(
                self._con,
                "DELETE FROM auth_session WHERE absolute_expires_at <= ? "
                "OR expires_at <= ? OR revoked_at IS NOT NULL",
                (now_text, now_text),
            )
            removed += execute(
                self._con,
                "DELETE FROM auth_oauth_transaction WHERE expires_at <= ? "
                "OR consumed_at IS NOT NULL",
                (now_text,),
            )
            removed += execute(
                self._con,
                "DELETE FROM auth_invite_flow WHERE expires_at <= ? "
                "OR consumed_at IS NOT NULL",
                (now_text,),
            )
            removed += execute(
                self._con,
                "DELETE FROM auth_pending_signup WHERE expires_at < ? "
                "OR consumed_at IS NOT NULL",
                (now_text,),
            )
        return removed

    # --- personal access tokens (§4.10) ------------------------------

    def create_access_token(
        self, token: PersonalAccessToken, *, secret_hmac: str, max_live: int
    ) -> None:
        """The deletion guard and the cap are read inside this transaction,
        like ``issue_session``'s: a creation racing a freeze, or a second
        creation, sees the other's write or loses to it."""

        user = to_uuid_text(token.user_id)
        with atomic(self._con):
            self._guard_user_not_deleting(token.user_id)
            live = fetch_one(
                self._con,
                "SELECT COUNT(*) AS n FROM auth_personal_access_token "
                "WHERE user_id = ? AND revoked_at IS NULL AND expires_at > ?",
                (user, to_timestamp_text(token.created_at)),
            )
            if live is not None and int(live["n"]) >= max_live:
                raise TooManyAccessTokensError(str(token.user_id))
            try:
                self._con.execute(
                    f"INSERT INTO auth_personal_access_token "
                    f"({_ACCESS_TOKEN_COLUMNS}, secret_hmac) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        token.id,
                        token.public_id,
                        user,
                        token.name,
                        to_json_text(sorted(token.scopes)),
                        token.generation,
                        to_timestamp_text(token.created_at),
                        to_timestamp_text(token.expires_at),
                        to_timestamp_text(token.last_used_at),
                        to_timestamp_text(token.revoked_at),
                        secret_hmac,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if "auth_personal_access_token.public_id" in str(exc):
                    raise DuplicateAccessTokenError(token.public_id) from exc
                raise

    def resolve_access_token(
        self, public_id: str
    ) -> tuple[PersonalAccessToken, str, AuthUser] | None:
        token_columns = ", ".join(
            f"t.{c.strip()} AS t_{c.strip()}" for c in _ACCESS_TOKEN_COLUMNS.split(",")
        )
        user_columns = ", ".join(
            f"u.{c.strip()} AS u_{c.strip()}" for c in _USER_COLUMNS.split(",")
        )
        row = fetch_one(
            self._con,
            f"SELECT {token_columns}, t.secret_hmac AS t_secret_hmac, {user_columns} "
            "FROM auth_personal_access_token t JOIN auth_user u ON u.id = t.user_id "
            "WHERE t.public_id = ?",
            (public_id,),
        )
        if row is None:
            return None
        return (
            _to_access_token(row, prefix="t_"),
            str(row["t_secret_hmac"]),
            _to_user(row, prefix="u_"),
        )

    def list_access_tokens(
        self, user_id: AuthUserId, *, include_revoked: bool = False
    ) -> list[PersonalAccessToken]:
        live = "" if include_revoked else " AND revoked_at IS NULL"
        rows = fetch_all(
            self._con,
            f"SELECT {_ACCESS_TOKEN_COLUMNS} FROM auth_personal_access_token "
            f"WHERE user_id = ?{live} "
            "ORDER BY created_at DESC, id DESC",
            (to_uuid_text(user_id),),
        )
        return [_to_access_token(row) for row in rows]

    def touch_access_token(
        self, token_id: str, *, at: datetime, stale_before: datetime
    ) -> bool:
        return (
            execute(
                self._con,
                "UPDATE auth_personal_access_token SET last_used_at = ? "
                "WHERE id = ? AND (last_used_at IS NULL OR last_used_at <= ?)",
                (to_timestamp_text(at), token_id, to_timestamp_text(stale_before)),
            )
            == 1
        )

    def revoke_access_token(
        self, user_id: AuthUserId, token_id: str, *, at: datetime
    ) -> bool:
        return (
            execute(
                self._con,
                "UPDATE auth_personal_access_token SET revoked_at = ? "
                "WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                (to_timestamp_text(at), token_id, to_uuid_text(user_id)),
            )
            == 1
        )

    def revoke_access_tokens_for_user(
        self, user_id: AuthUserId, *, at: datetime
    ) -> int:
        return execute(
            self._con,
            "UPDATE auth_personal_access_token SET revoked_at = ? "
            "WHERE user_id = ? AND revoked_at IS NULL",
            (to_timestamp_text(at), to_uuid_text(user_id)),
        )

    def sweep_access_tokens(self, *, ended_before: datetime) -> int:
        cutoff = to_timestamp_text(ended_before)
        return execute(
            self._con,
            "DELETE FROM auth_personal_access_token "
            "WHERE revoked_at < ? OR expires_at < ?",
            (cutoff, cutoff),
        )

    # --- OAuth accounts ----------------------------------------------

    def get_oauth_account(
        self, provider: OAuthProvider, provider_account_id: str
    ) -> OAuthAccount | None:
        row = fetch_one(
            self._con,
            "SELECT provider, provider_account_id, user_id, email_at_link, "
            "linked_at FROM auth_oauth_account "
            "WHERE provider = ? AND provider_account_id = ?",
            (provider, provider_account_id),
        )
        return None if row is None else _to_oauth_account(row)

    def link_oauth_account(self, account: OAuthAccount) -> None:
        with atomic(self._con):
            self._guard_user_not_deleting(account.user_id)
            execute(
                self._con,
                "INSERT INTO auth_oauth_account (provider, provider_account_id, "
                "user_id, email_at_link, linked_at) VALUES (?, ?, ?, ?, ?)",
                (
                    account.provider,
                    account.provider_account_id,
                    to_uuid_text(account.user_id),
                    account.email_at_link,
                    to_timestamp_text(account.linked_at),
                ),
            )

    def list_oauth_accounts_for_user(self, user_id: AuthUserId) -> list[OAuthAccount]:
        rows = fetch_all(
            self._con,
            "SELECT provider, provider_account_id, user_id, email_at_link, "
            "linked_at FROM auth_oauth_account WHERE user_id = ? "
            "ORDER BY linked_at, provider",
            (to_uuid_text(user_id),),
        )
        return [_to_oauth_account(row) for row in rows]

    # --- OAuth transactions (§4.6a) ----------------------------------

    def create_oauth_transaction(self, txn: OAuthTransaction) -> None:
        execute(
            self._con,
            f"INSERT INTO auth_oauth_transaction ({_TXN_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                txn.state_hash,
                txn.provider,
                txn.browser_binding_hmac,
                txn.pkce_verifier,
                txn.oidc_nonce,
                to_uuid_text(txn.invite_id),
                txn.next_path,
                to_timestamp_text(txn.created_at),
                to_timestamp_text(txn.expires_at),
                to_timestamp_text(txn.consumed_at),
            ),
        )

    def consume_oauth_transaction(
        self, state_hash: str, *, now: datetime
    ) -> OAuthTransaction | None:
        now_text = to_timestamp_text(now)
        with atomic(self._con):
            changed = execute(
                self._con,
                "UPDATE auth_oauth_transaction SET consumed_at = ? "
                "WHERE state_hash = ? AND consumed_at IS NULL AND expires_at > ?",
                (now_text, state_hash, now_text),
            )
            if changed != 1:
                return None
            row = fetch_one(
                self._con,
                f"SELECT {_TXN_COLUMNS} FROM auth_oauth_transaction "
                "WHERE state_hash = ?",
                (state_hash,),
            )
        return None if row is None else _to_oauth_transaction(row)

    # --- TOTP + recovery codes (§4.9) --------------------------------

    def get_totp_credential(self, user_id: AuthUserId) -> TotpCredential | None:
        row = fetch_one(
            self._con,
            "SELECT user_id, secret_ciphertext, key_version, confirmed_at, "
            "last_used_time_step, created_at FROM auth_totp_credential "
            "WHERE user_id = ?",
            (to_uuid_text(user_id),),
        )
        return None if row is None else _to_totp(row)

    def upsert_totp_credential(
        self,
        *,
        user_id: AuthUserId,
        secret_ciphertext: bytes,
        key_version: str,
        created_at: datetime,
    ) -> None:
        with atomic(self._con):
            self._guard_user_not_deleting(user_id)
            execute(
                self._con,
                "INSERT INTO auth_totp_credential (user_id, secret_ciphertext, "
                "key_version, created_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (user_id) DO UPDATE SET "
                "secret_ciphertext = excluded.secret_ciphertext, "
                "key_version = excluded.key_version, "
                "confirmed_at = NULL, last_used_time_step = NULL, "
                "created_at = excluded.created_at",
                (
                    to_uuid_text(user_id),
                    secret_ciphertext,
                    key_version,
                    to_timestamp_text(created_at),
                ),
            )

    def reseal_totp_credential(
        self, user_id: AuthUserId, *, secret_ciphertext: bytes, key_version: str
    ) -> None:
        with atomic(self._con):
            execute(
                self._con,
                "UPDATE auth_totp_credential SET secret_ciphertext = ?, "
                "key_version = ? WHERE user_id = ?",
                (secret_ciphertext, key_version, to_uuid_text(user_id)),
            )

    def list_totp_credentials(self) -> list[TotpCredential]:
        rows = fetch_all(
            self._con,
            "SELECT user_id, secret_ciphertext, key_version, confirmed_at, "
            "last_used_time_step, created_at FROM auth_totp_credential "
            "ORDER BY user_id",
        )
        return [_to_totp(row) for row in rows]

    def confirm_totp(self, user_id: AuthUserId, at: datetime) -> None:
        with atomic(self._con):
            self._guard_user_not_deleting(user_id)
            execute(
                self._con,
                "UPDATE auth_totp_credential SET confirmed_at = ? WHERE user_id = ?",
                (to_timestamp_text(at), to_uuid_text(user_id)),
            )

    def claim_totp_time_step(self, user_id: AuthUserId, step: int) -> bool:
        with atomic(self._con):
            self._guard_user_not_deleting(user_id)
            changed = execute(
                self._con,
                "UPDATE auth_totp_credential SET last_used_time_step = ? "
                "WHERE user_id = ? AND (last_used_time_step IS NULL "
                "OR last_used_time_step < ?)",
                (step, to_uuid_text(user_id), step),
            )
            return changed == 1

    def replace_recovery_codes(
        self,
        user_id: AuthUserId,
        codes: list[tuple[str, str]],
        *,
        created_at: datetime,
    ) -> None:
        with atomic(self._con):
            self._guard_user_not_deleting(user_id)
            execute(
                self._con,
                "DELETE FROM auth_recovery_code WHERE user_id = ?",
                (to_uuid_text(user_id),),
            )
            for code_id, code_hash in codes:
                self._con.execute(
                    "INSERT INTO auth_recovery_code (id, user_id, code_hash, "
                    "created_at) VALUES (?, ?, ?, ?)",
                    (
                        code_id,
                        to_uuid_text(user_id),
                        code_hash,
                        to_timestamp_text(created_at),
                    ),
                )

    def redeem_recovery_code(
        self, user_id: AuthUserId, code_hash: str, at: datetime
    ) -> bool:
        with atomic(self._con):
            self._guard_user_not_deleting(user_id)
            changed = execute(
                self._con,
                "UPDATE auth_recovery_code SET used_at = ? "
                "WHERE user_id = ? AND code_hash = ? AND used_at IS NULL",
                (to_timestamp_text(at), to_uuid_text(user_id), code_hash),
            )
            return changed == 1

    # --- invite flows (§4.5) ------------------------------------------

    def create_invite_flow(self, flow: InviteFlow) -> None:
        execute(
            self._con,
            "INSERT INTO auth_invite_flow (id, invite_id, flow_hmac, created_at, "
            "expires_at, consumed_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                flow.id,
                to_uuid_text(flow.invite_id),
                flow.flow_hmac,
                to_timestamp_text(flow.created_at),
                to_timestamp_text(flow.expires_at),
                to_timestamp_text(flow.consumed_at),
            ),
        )

    def consume_invite_flow(self, flow_id: str, *, now: datetime) -> InviteFlow | None:
        now_text = to_timestamp_text(now)
        with atomic(self._con):
            changed = execute(
                self._con,
                "UPDATE auth_invite_flow SET consumed_at = ? "
                "WHERE id = ? AND consumed_at IS NULL AND expires_at > ?",
                (now_text, flow_id, now_text),
            )
            if changed != 1:
                return None
            row = fetch_one(
                self._con,
                "SELECT id, invite_id, flow_hmac, created_at, expires_at, "
                "consumed_at FROM auth_invite_flow WHERE id = ?",
                (flow_id,),
            )
        return None if row is None else _to_invite_flow(row)

    # --- pending sign-ups ----------------------------------------------

    def add_pending_signup(self, signup: PendingSignup) -> None:
        with atomic(self._con):
            # Keep the newest MAX-1 live links for the address, so this one
            # makes MAX; older and dead unconsumed rows go.
            execute(
                self._con,
                "DELETE FROM auth_pending_signup "
                "WHERE email_normalized = ? AND consumed_at IS NULL "
                "AND id NOT IN (SELECT id FROM auth_pending_signup "
                "WHERE email_normalized = ? AND consumed_at IS NULL "
                "AND expires_at > ? ORDER BY created_at DESC, rowid DESC LIMIT ?)",
                (
                    signup.email_normalized,
                    signup.email_normalized,
                    to_timestamp_text(signup.created_at),
                    MAX_LIVE_PENDING_SIGNUPS - 1,
                ),
            )
            execute(
                self._con,
                "INSERT INTO auth_pending_signup (id, email_normalized, invite_id, "
                "password_hash, token_hash, created_at, expires_at, consumed_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    signup.id,
                    signup.email_normalized,
                    to_uuid_text(signup.invite_id),
                    signup.password_hash,
                    signup.token_hash,
                    to_timestamp_text(signup.created_at),
                    to_timestamp_text(signup.expires_at),
                    to_timestamp_text(signup.consumed_at),
                ),
            )

    def get_pending_signup_by_token_hash(self, token_hash: str) -> PendingSignup | None:
        row = fetch_one(
            self._con,
            "SELECT id, email_normalized, invite_id, password_hash, token_hash, "
            "created_at, expires_at, consumed_at FROM auth_pending_signup "
            "WHERE token_hash = ?",
            (token_hash,),
        )
        if row is None:
            return None
        return PendingSignup(
            id=row["id"],
            email_normalized=row["email_normalized"],
            invite_id=AuthInviteId(UUID(row["invite_id"])),
            password_hash=row["password_hash"],
            token_hash=row["token_hash"],
            created_at=require_timestamp(row["created_at"], column="created_at"),
            expires_at=require_timestamp(row["expires_at"], column="expires_at"),
            consumed_at=from_timestamp_text(row["consumed_at"]),
        )

    def consume_pending_signup(self, signup_id: str, *, at: datetime) -> bool:
        at_text = to_timestamp_text(at)
        with atomic(self._con):
            if (
                execute(
                    self._con,
                    "UPDATE auth_pending_signup SET consumed_at = ? "
                    "WHERE id = ? AND consumed_at IS NULL",
                    (at_text, signup_id),
                )
                != 1
            ):
                return False
            # The account exists now: the address's other links are void.
            execute(
                self._con,
                "UPDATE auth_pending_signup SET consumed_at = ? "
                "WHERE consumed_at IS NULL AND email_normalized = "
                "(SELECT email_normalized FROM auth_pending_signup WHERE id = ?)",
                (at_text, signup_id),
            )
        return True

    # --- what an account can download about itself ---------------------

    def list_sessions_for_user(self, user_id: AuthUserId) -> list[AuthSession]:
        rows = fetch_all(
            self._con,
            f"SELECT {_SESSION_COLUMNS} FROM auth_session WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (to_uuid_text(user_id),),
        )
        return [_to_session(row) for row in rows]

    def list_invites_issued_by(self, user_id: AuthUserId) -> list[AuthInvite]:
        rows = fetch_all(
            self._con,
            f"SELECT {_INVITE_COLUMNS} FROM auth_invite WHERE invited_by = ? "
            "ORDER BY created_at DESC, id DESC",
            (to_uuid_text(user_id),),
        )
        return [_to_invite(row) for row in rows]

    def list_invites_for_email(self, email_normalized: str) -> list[AuthInvite]:
        rows = fetch_all(
            self._con,
            f"SELECT {_INVITE_COLUMNS} FROM auth_invite WHERE email_normalized = ? "
            "ORDER BY created_at DESC, id DESC",
            (email_normalized,),
        )
        return [_to_invite(row) for row in rows]

    def list_access_requests_for_email(
        self, email_normalized: str
    ) -> list[AccessRequest]:
        rows = fetch_all(
            self._con,
            f"SELECT {_ACCESS_REQUEST_COLUMNS} FROM auth_access_request "
            "WHERE email_normalized = ? ORDER BY created_at DESC, id DESC",
            (email_normalized,),
        )
        return [_to_access_request(row) for row in rows]

    def count_unused_recovery_codes(self, user_id: AuthUserId) -> int:
        row = fetch_one(
            self._con,
            "SELECT COUNT(*) AS n FROM auth_recovery_code "
            "WHERE user_id = ? AND used_at IS NULL",
            (to_uuid_text(user_id),),
        )
        return int(row["n"]) if row is not None else 0

    # --- meta (§4.0, §12) ----------------------------------------------

    def get_meta(self, key: str) -> str | None:
        row = fetch_one(self._con, "SELECT value FROM auth_meta WHERE key = ?", (key,))
        return None if row is None else str(row["value"])

    def set_meta(self, key: str, value: str, *, at: datetime) -> None:
        execute(
            self._con,
            "INSERT INTO auth_meta (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT (key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, value, to_timestamp_text(at)),
        )

    def current_generation(self) -> int:
        value = self.get_meta(META_SESSION_GENERATION)
        return 1 if value is None else int(value)

    def bump_generation(self, *, at: datetime) -> int:
        with atomic(self._con):
            bumped = self.current_generation() + 1
            self.set_meta(META_SESSION_GENERATION, str(bumped), at=at)
        return bumped


# --- Row → DTO converters --------------------------------------------


def _field(row: sqlite3.Row, name: str, prefix: str) -> Any:
    return row[f"{prefix}{name}" if prefix else name]


def _to_user(row: sqlite3.Row, prefix: str = "") -> AuthUser:
    return AuthUser(
        id=AuthUserId(UUID(_field(row, "id", prefix))),
        email=_field(row, "email", prefix),
        email_normalized=_field(row, "email_normalized", prefix),
        email_verified=require_bool(
            _field(row, "email_verified", prefix), column="email_verified"
        ),
        display_name=_field(row, "display_name", prefix),
        password_hash=_field(row, "password_hash", prefix),
        role=_field(row, "role", prefix),
        status=_field(row, "status", prefix),
        created_at=require_timestamp(
            _field(row, "created_at", prefix), column="created_at"
        ),
        password_changed_at=from_timestamp_text(
            _field(row, "password_changed_at", prefix)
        ),
        last_login_at=from_timestamp_text(_field(row, "last_login_at", prefix)),
        ui_language=_field(row, "ui_language", prefix),
    )


def _to_invite(row: sqlite3.Row) -> AuthInvite:
    invited_by = row["invited_by"]
    accepted_user = row["accepted_user_id"]
    return AuthInvite(
        id=AuthInviteId(UUID(row["id"])),
        email_normalized=row["email_normalized"],
        role=row["role"],
        purpose=row["purpose"],
        invited_by=None if invited_by is None else AuthUserId(UUID(invited_by)),
        created_at=require_timestamp(row["created_at"], column="created_at"),
        expires_at=require_timestamp(row["expires_at"], column="expires_at"),
        accepted_at=from_timestamp_text(row["accepted_at"]),
        revoked_at=from_timestamp_text(row["revoked_at"]),
        accepted_user_id=(
            None if accepted_user is None else AuthUserId(UUID(accepted_user))
        ),
        # Normalised, not read raw: rows written before the relay-named
        # vocabulary still hold `sent`/`failed`, and no migration may rewrite
        # them — see `delivery_state_from_row`.
        delivery_state=delivery_state_from_row(row["delivery_state"]),
        delivery_last_attempt_at=from_timestamp_text(row["delivery_last_attempt_at"]),
        delivery_error=row["delivery_error"],
        rotated_at=from_timestamp_text(row["rotated_at"]),
        rotation_count=int(row["rotation_count"]),
    )


def _to_session(row: sqlite3.Row, prefix: str = "") -> AuthSession:
    return AuthSession(
        id_hash=_field(row, "id", prefix),
        user_id=AuthUserId(UUID(_field(row, "user_id", prefix))),
        state=_field(row, "state", prefix),
        generation=int(_field(row, "generation", prefix)),
        created_at=require_timestamp(
            _field(row, "created_at", prefix), column="created_at"
        ),
        last_used_at=require_timestamp(
            _field(row, "last_used_at", prefix), column="last_used_at"
        ),
        expires_at=require_timestamp(
            _field(row, "expires_at", prefix), column="expires_at"
        ),
        absolute_expires_at=require_timestamp(
            _field(row, "absolute_expires_at", prefix), column="absolute_expires_at"
        ),
        mfa_verified_at=from_timestamp_text(_field(row, "mfa_verified_at", prefix)),
        user_agent_hash=_field(row, "user_agent_hash", prefix),
        ip_hash=_field(row, "ip_hash", prefix),
        revoked_at=from_timestamp_text(_field(row, "revoked_at", prefix)),
    )


def _to_access_token(row: sqlite3.Row, prefix: str = "") -> PersonalAccessToken:
    return PersonalAccessToken(
        id=_field(row, "id", prefix),
        public_id=_field(row, "public_id", prefix),
        user_id=AuthUserId(UUID(_field(row, "user_id", prefix))),
        name=_field(row, "name", prefix),
        scopes=tuple(from_json_text(_field(row, "scopes", prefix))),
        generation=int(_field(row, "generation", prefix)),
        created_at=require_timestamp(
            _field(row, "created_at", prefix), column="created_at"
        ),
        expires_at=require_timestamp(
            _field(row, "expires_at", prefix), column="expires_at"
        ),
        last_used_at=from_timestamp_text(_field(row, "last_used_at", prefix)),
        revoked_at=from_timestamp_text(_field(row, "revoked_at", prefix)),
    )


def _to_oauth_account(row: sqlite3.Row) -> OAuthAccount:
    return OAuthAccount(
        provider=row["provider"],
        provider_account_id=row["provider_account_id"],
        user_id=AuthUserId(UUID(row["user_id"])),
        email_at_link=row["email_at_link"],
        linked_at=require_timestamp(row["linked_at"], column="linked_at"),
    )


def _to_oauth_transaction(row: sqlite3.Row) -> OAuthTransaction:
    invite_id = row["invite_id"]
    return OAuthTransaction(
        state_hash=row["state_hash"],
        provider=row["provider"],
        browser_binding_hmac=row["browser_binding_hmac"],
        pkce_verifier=row["pkce_verifier"],
        oidc_nonce=row["oidc_nonce"],
        invite_id=None if invite_id is None else AuthInviteId(UUID(invite_id)),
        next_path=row["next_path"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
        expires_at=require_timestamp(row["expires_at"], column="expires_at"),
        consumed_at=from_timestamp_text(row["consumed_at"]),
    )


def _to_totp(row: sqlite3.Row) -> TotpCredential:
    step = row["last_used_time_step"]
    return TotpCredential(
        user_id=AuthUserId(UUID(row["user_id"])),
        secret_ciphertext=row["secret_ciphertext"],
        key_version=row["key_version"],
        confirmed_at=from_timestamp_text(row["confirmed_at"]),
        last_used_time_step=None if step is None else int(step),
        created_at=require_timestamp(row["created_at"], column="created_at"),
    )


def _to_user_deletion(row: sqlite3.Row) -> UserDeletionOperation:
    return UserDeletionOperation(
        id=row["id"],
        target_user_id=AuthUserId(row["target_user_id"]),
        target_email_hint=row["target_email_hint"],
        actor_user_id=(
            None if row["actor_user_id"] is None else AuthUserId(row["actor_user_id"])
        ),
        stage=row["stage"],
        resume_stage=row["resume_stage"],
        attempts=row["attempts"],
        next_attempt_at=from_timestamp_text(row["next_attempt_at"]),
        error_category=row["error_category"],
        error_message=row["error_message"],
        claim_token=row["claim_token"],
        boot_id=row["boot_id"],
        claimed_at=from_timestamp_text(row["claimed_at"]),
        created_at=require_timestamp(row["created_at"], column="created_at"),
        updated_at=require_timestamp(row["updated_at"], column="updated_at"),
        completed_at=from_timestamp_text(row["completed_at"]),
    )


def _to_access_request(row: sqlite3.Row) -> AccessRequest:
    return AccessRequest(
        id=row["id"],
        email=row["email"],
        email_normalized=row["email_normalized"],
        note=row["note"],
        status=row["status"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
        handled_by=(
            None if row["handled_by"] is None else AuthUserId(row["handled_by"])
        ),
        handled_at=from_timestamp_text(row["handled_at"]),
        invite_id=(
            None if row["invite_id"] is None else AuthInviteId(row["invite_id"])
        ),
    )


def _to_invite_flow(row: sqlite3.Row) -> InviteFlow:
    return InviteFlow(
        id=row["id"],
        invite_id=AuthInviteId(UUID(row["invite_id"])),
        flow_hmac=row["flow_hmac"],
        created_at=require_timestamp(row["created_at"], column="created_at"),
        expires_at=require_timestamp(row["expires_at"], column="expires_at"),
        consumed_at=from_timestamp_text(row["consumed_at"]),
    )


def _keyset_before(
    after: tuple[datetime, str] | None,
) -> tuple[str, list[object]]:
    """The WHERE clause for a newest-first keyset page.

    ``<`` because these lists descend: the cursor names the last row of the
    page just served, so the next page is everything strictly older. The id is
    in the comparison because two rows can share a timestamp, and a cursor that
    ignored the tie would drop or repeat one of them.
    """

    if after is None:
        return "", []
    return "WHERE (created_at, id) < (?, ?)", [to_timestamp_text(after[0]), after[1]]


def _limit_clause(limit: int | None) -> str:
    return "" if limit is None else " LIMIT ?"
