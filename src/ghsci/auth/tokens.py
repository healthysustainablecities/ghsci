"""Personal access tokens (21_MULTI_USER.md §4.10) — pure policy over the
repository.

A token is ``ghsci_pat_<public id>_<secret>``:

- the fixed ``ghsci_pat_`` prefix lets a secret scanner recognise one in a
  commit, a paste or a log;
- the public id, 12 base62 characters, locates the row in one indexed read.
  It is not a secret: the token list shows it, so a leaked token can be
  matched to the row to revoke;
- the secret, 43 base62 characters: 256 random bits.

Base62 throughout, so the two separators are unambiguous and a double click
selects the whole token.

The store keeps an HMAC-SHA256 of the whole token, keyed by a subkey of
``GHSCI_AUTH__SECRET_KEY``, compared in constant time. Keyed where a session id
is a bare SHA-256: a token lives for months rather than days and is pasted
into notebooks, so a copy of ``auth.sqlite`` alone must verify nothing. The
price is that rotating the secret ends every token, which the runbook says.

Like ``SessionService``, the service holds no connection: every method takes
the repository its caller checked out, so the policy is testable over a temp
store.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string
from datetime import datetime, timedelta
from typing import Final

from ghsci.auth.errors import InvalidAccessTokenError
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.identity import (
    AccessTokenScope,
    AuthUser,
    DuplicateAccessTokenError,
    IdentityRepository,
    PersonalAccessToken,
)

TOKEN_PREFIX: Final = "ghsci_pat_"  # noqa: S105 - the public prefix, not a token

#: Every scope a token may hold, in the order the API lists them. What each
#: one reaches is ``ghsci.api.token_scopes``: a closed map of routes, so a
#: scope added here grants nothing until routes are given to it.
TOKEN_SCOPES: Final[tuple[AccessTokenScope, ...]] = ("projects:read", "workflows:run")

#: How often ``last_used_at`` may be written for one token. A busy script then
#: costs one write per interval, not one per request — the session's rule
#: (``sessions.TOUCH_INTERVAL``) for the same reason.
LAST_USED_WRITE_INTERVAL: Final = timedelta(minutes=15)

#: Live tokens one account may hold. Bounds the table against a script that
#: creates instead of reusing, and keeps the list a page long.
MAX_LIVE_TOKENS_PER_USER: Final = 50

#: How long a revoked or expired token's row is kept before the sweep drops it:
#: long enough for the list to say "expired" and for a refusal to say why.
ENDED_TOKEN_RETENTION: Final = timedelta(days=30)

_ALPHABET: Final = string.ascii_letters + string.digits
_PUBLIC_ID_CHARS: Final = 12
#: 43 × log2(62) ≈ 256.03 bits.
_SECRET_CHARS: Final = 43
_SHAPE: Final = re.compile(
    rf"{TOKEN_PREFIX}([A-Za-z0-9]{{{_PUBLIC_ID_CHARS}}})_[A-Za-z0-9]{{{_SECRET_CHARS}}}"
)
#: Domain separation: the token MAC never shares a key with the IP and
#: user-agent fingerprints, which use the server secret directly.
_KEY_LABEL: Final = b"ghsci personal access token v1"
#: A fresh public id is drawn this many times before giving up. One draw
#: colliding is a 2^-71 event per existing token; three is belt and braces.
_DRAWS: Final = 3


def _random(length: int) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def new_access_token() -> tuple[str, str]:
    """A fresh token and its public id. The token exists only in this return
    value and the one response that shows it."""

    public_id = _random(_PUBLIC_ID_CHARS)
    return f"{TOKEN_PREFIX}{public_id}_{_random(_SECRET_CHARS)}", public_id


def parse_access_token(raw: str) -> str | None:
    """The public id of a well-formed token, else ``None``. ``fullmatch``, so
    a trailing newline is not a token either."""

    match = _SHAPE.fullmatch(raw)
    return None if match is None else match.group(1)


class AccessTokenService:
    """Issue and resolve tokens; the expiry rule; the throttled last use."""

    def __init__(self, settings: AuthSettings) -> None:
        if settings.secret_key is None:
            raise ValueError("AccessTokenService requires auth.secret_key")
        self._key = hmac.new(
            settings.secret_key.get_secret_value().encode("utf-8"),
            _KEY_LABEL,
            hashlib.sha256,
        ).digest()
        self._default_ttl = timedelta(days=settings.access_token_default_ttl_days)
        self._max_ttl_days = settings.access_token_max_ttl_days

    def digest(self, raw: str) -> str:
        """The at-rest form: HMAC-SHA256 hex of the whole token."""

        return hmac.new(self._key, raw.encode("utf-8"), hashlib.sha256).hexdigest()

    def expires_at(self, days: int | None, *, now: datetime) -> datetime:
        """When a token made ``now`` ends. Expiry is never optional: ``None``
        is the default lifetime, and more than the ceiling is refused, not
        clamped — a caller asking for two years should hear that it cannot."""

        if days is None:
            return now + self._default_ttl
        if not 1 <= days <= self._max_ttl_days:
            raise ValueError(f"a token lives between 1 and {self._max_ttl_days} days")
        return now + timedelta(days=days)

    def issue(
        self,
        repo: IdentityRepository,
        user: AuthUser,
        *,
        name: str,
        scopes: list[AccessTokenScope],
        now: datetime,
        expires_at: datetime,
    ) -> tuple[PersonalAccessToken, str]:
        """Store a new token; returns it and the **raw** value, which exists
        nowhere else once the response is sent."""

        for _ in range(_DRAWS):
            raw, public_id = new_access_token()
            token = PersonalAccessToken(
                id=str(new_row_id()),
                public_id=public_id,
                user_id=user.id,
                name=name,
                scopes=tuple(sorted(set(scopes))),
                generation=repo.current_generation(),
                created_at=now,
                expires_at=expires_at,
            )
            try:
                repo.create_access_token(
                    token,
                    secret_hmac=self.digest(raw),
                    max_live=MAX_LIVE_TOKENS_PER_USER,
                )
            except DuplicateAccessTokenError:
                continue
            return token, raw
        raise RuntimeError("no unused public id in three draws")

    def resolve(
        self, repo: IdentityRepository, raw: str, *, now: datetime
    ) -> tuple[PersonalAccessToken, AuthUser]:
        """The resolution rule: the public id locates the row, the MAC is
        compared in constant time, then revoked, expired, a stale generation
        or an owner who is not active each refuse it — every refusal the one
        ``InvalidAccessTokenError``, its reason for the audit trail only."""

        presented = self.digest(raw)
        public_id = parse_access_token(raw)
        if public_id is None:
            raise InvalidAccessTokenError("malformed")
        found = repo.resolve_access_token(public_id)
        if found is None:
            raise InvalidAccessTokenError("unknown")
        token, stored, user = found
        if not hmac.compare_digest(stored, presented):
            raise InvalidAccessTokenError(
                "mismatch", token_id=token.id, user_id=str(user.id)
            )
        reason = None
        if token.revoked_at is not None:
            reason = "revoked"
        elif token.expires_at <= now:
            reason = "expired"
        elif token.generation != repo.current_generation():
            reason = "superseded"
        elif user.status != "active":
            reason = "inactive"
        if reason is not None:
            raise InvalidAccessTokenError(
                reason, token_id=token.id, user_id=str(user.id)
            )
        return token, user

    def touch_if_stale(
        self, repo: IdentityRepository, token: PersonalAccessToken, *, now: datetime
    ) -> bool:
        """Record a use, at most once per ``LAST_USED_WRITE_INTERVAL``. True
        when this call wrote — which is also when the use is audited."""

        if (
            token.last_used_at is not None
            and now - token.last_used_at < LAST_USED_WRITE_INTERVAL
        ):
            return False
        return repo.touch_access_token(
            token.id, at=now, stale_before=now - LAST_USED_WRITE_INTERVAL
        )


__all__ = [
    "ENDED_TOKEN_RETENTION",
    "LAST_USED_WRITE_INTERVAL",
    "MAX_LIVE_TOKENS_PER_USER",
    "TOKEN_PREFIX",
    "TOKEN_SCOPES",
    "AccessTokenService",
    "new_access_token",
    "parse_access_token",
]
