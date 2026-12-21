"""Session mechanics (21_MULTI_USER.md §4.2, §4.9) — pure policy over the
repository.

The service holds no connection: every method takes the repository (checked
out per-request by the caller), so the policy — TTL selection, resolution
rules, rotation-on-privilege-change, the coarse idle refresh — is
unit-testable against an in-memory store without touching the pool.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ghsci.auth.passwords import hash_token, hmac_value, new_token
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.interfaces.identity import (
    AuthSession,
    AuthUser,
    IdentityRepository,
    SessionState,
)

#: The coarse idle-refresh threshold (§4.2): rewrite ``expires_at`` only when
#: this much has elapsed, so auth writes stay at login frequency.
TOUCH_INTERVAL = timedelta(minutes=15)

#: How often the API deletes expired and revoked sessions, spent OAuth
#: transactions and invite flows (``create_app_from_deployment``'s periodic
#: loop). Named here because the privacy notice states it: a row past its expiry
#: is gone within this long while the API runs.
SESSION_SWEEP_INTERVAL_S = 900


def utcnow() -> datetime:
    return datetime.now(UTC)


class SessionService:
    """Issue / resolve / rotate / revoke, with role-dependent TTLs."""

    def __init__(self, settings: AuthSettings) -> None:
        if settings.secret_key is None:
            raise ValueError("SessionService requires auth.secret_key")
        self._secret = settings.secret_key.get_secret_value()
        self._member_idle = timedelta(seconds=settings.session_idle_ttl_s)
        self._member_absolute = timedelta(seconds=settings.session_absolute_ttl_s)
        self._admin_idle = timedelta(seconds=settings.admin_session_idle_ttl_s)
        self._admin_absolute = timedelta(seconds=settings.admin_session_absolute_ttl_s)
        self._recent_mfa = timedelta(seconds=settings.recent_mfa_window_s)

    # --- helpers ------------------------------------------------------

    def _ttls(self, user: AuthUser) -> tuple[timedelta, timedelta]:
        if user.role == "admin":
            return self._admin_idle, self._admin_absolute
        return self._member_idle, self._member_absolute

    def fingerprint(self, value: str | None) -> str | None:
        """HMAC a low-entropy diagnostic (IP, user agent) — never a bare hash
        (§4.8)."""

        return None if value is None else hmac_value(self._secret, value)

    def sign_reset(self, value: str) -> str:
        """The signature of a password reset link. A key of its own, and not
        one ``fingerprint`` could be asked for: fingerprints of text the client
        picks (its user agent) are stored, so under the shared key a reader of
        the database could have one computed that is a valid link."""

        return hmac_value(f"{self._secret}|password-reset", value)

    # --- lifecycle ----------------------------------------------------

    def issue(
        self,
        repo: IdentityRepository,
        user: AuthUser,
        *,
        state: SessionState,
        now: datetime,
        client_ip: str | None,
        user_agent: str | None,
        mfa_verified_at: datetime | None = None,
    ) -> str:
        """Create a session; returns the **raw** cookie value — the only
        moment it exists server-side."""

        raw = new_token()
        idle, absolute = self._ttls(user)
        repo.issue_session(
            AuthSession(
                id_hash=hash_token(raw),
                user_id=user.id,
                state=state,
                generation=repo.current_generation(),
                created_at=now,
                last_used_at=now,
                expires_at=min(now + idle, now + absolute),
                absolute_expires_at=now + absolute,
                mfa_verified_at=mfa_verified_at,
                user_agent_hash=self.fingerprint(user_agent),
                ip_hash=self.fingerprint(client_ip),
            )
        )
        return raw

    def resolve(
        self, repo: IdentityRepository, raw_token: str, *, now: datetime
    ) -> tuple[AuthSession, AuthUser] | None:
        """The §4.2 resolution rule — every rejection is uniform ``None``:
        revoked, idle-expired, absolutely-expired, stale generation, or a
        non-active user. A ``pending_mfa`` session resolves; route classes
        decide what accepts it."""

        pair = repo.resolve_session(hash_token(raw_token))
        if pair is None:
            return None
        session, user = pair
        if (
            session.revoked_at is not None
            or session.expires_at <= now
            or session.absolute_expires_at <= now
            or session.generation != repo.current_generation()
            or user.status != "active"
        ):
            return None
        return session, user

    def touch_if_stale(
        self,
        repo: IdentityRepository,
        session: AuthSession,
        user: AuthUser,
        *,
        now: datetime,
    ) -> None:
        """Coarse sliding refresh: a write only when ≥15 min has elapsed, and
        never past the absolute cap (§4.2)."""

        if now - session.last_used_at < TOUCH_INTERVAL:
            return
        idle, _ = self._ttls(user)
        repo.touch_session(
            session.id_hash,
            last_used_at=now,
            expires_at=min(now + idle, session.absolute_expires_at),
        )

    def rotate(
        self,
        repo: IdentityRepository,
        old_session: AuthSession | None,
        user: AuthUser,
        *,
        state: SessionState,
        now: datetime,
        client_ip: str | None,
        user_agent: str | None,
        mfa_verified_at: datetime | None = None,
    ) -> str:
        """Issue a new id and destroy the old row — one transaction.

        Required on every privilege boundary (§4.8 fixation, §4.9): login,
        invite acceptance, password change, pending_mfa → active promotion.
        """

        with repo.transaction():
            if old_session is not None:
                repo.delete_session(old_session.id_hash)
            return self.issue(
                repo,
                user,
                state=state,
                now=now,
                client_ip=client_ip,
                user_agent=user_agent,
                mfa_verified_at=mfa_verified_at,
            )

    def revoke(
        self, repo: IdentityRepository, raw_token: str, *, now: datetime
    ) -> None:
        repo.revoke_session(hash_token(raw_token), now)

    # --- policy questions --------------------------------------------

    def has_recent_mfa(
        self,
        session: AuthSession,
        *,
        now: datetime,
        max_age_s: int | None = None,
    ) -> bool:
        """The §4.9 recent-authentication check for sensitive admin ops.

        ``max_age_s`` lets a catastrophic operation demand a tighter window
        than ordinary administration without minting a second kind of session
        or duplicating timestamp arithmetic in route dependencies.
        """

        window = self._recent_mfa if max_age_s is None else timedelta(seconds=max_age_s)
        return (
            session.mfa_verified_at is not None
            and now - session.mfa_verified_at <= window
        )

    def has_recent_sign_in(self, session: AuthSession, *, now: datetime) -> bool:
        """Whether this session began inside the recent-authentication window.

        The re-authentication available to an account with neither a password
        nor an authenticator — one that signs in only with Google or GitHub:
        a fresh provider sign-in. Sessions rotate at every sign-in (§4.8), so
        ``created_at`` is when the person last proved who they are. Same
        window as :meth:`has_recent_mfa`, so "recent" means one thing.
        """

        return now - session.created_at <= self._recent_mfa
