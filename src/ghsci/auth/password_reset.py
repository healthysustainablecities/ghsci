"""Self-service password reset links (21_MULTI_USER.md §4.5).

The token is signed, not stored: ``<user id>.<expiry>.<HMAC>``, where the HMAC
covers the account's current password hash. Using a link changes that hash, so
a link works once, and any password change ends every link still in a mailbox.
Nothing is written when a link is asked for, so a stranger who asks for one
cannot cancel the owner's, as a one-live-row table would let them.
"""

from __future__ import annotations

import hmac
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from ghsci.storage.ids import AuthUserId
from ghsci.storage.interfaces.identity import AuthUser

#: How long a reset link works.
RESET_TTL = timedelta(hours=1)

#: ``SessionService.fingerprint``: HMAC-SHA256 under the server secret.
Sign = Callable[[str], str | None]


def _signature(sign: Sign, user: AuthUser, expires: int) -> str:
    return (
        sign(
            f"password-reset|{user.id}|{expires}|{user.email_normalized}"
            f"|{user.password_hash or ''}"
        )
        or ""
    )


def mint_reset_token(sign: Sign, user: AuthUser, now: datetime) -> str:
    expires = int((now + RESET_TTL).timestamp())
    return f"{user.id}.{expires}.{_signature(sign, user, expires)}"


def reset_token_user_id(token: str) -> AuthUserId | None:
    """The account a token names, before anything about it is trusted."""
    try:
        return AuthUserId(UUID(token.split(".", 1)[0]))
    except ValueError:
        return None


def reset_token_is_valid(sign: Sign, token: str, user: AuthUser, now: datetime) -> bool:
    """Signed by us for this account as it is now, and not expired."""
    parts = token.split(".")
    if len(parts) != 3 or re.fullmatch(r"[0-9]{1,12}", parts[1]) is None:
        return False
    expires = int(parts[1])
    # Compared as bytes: `compare_digest` refuses non-ASCII text.
    return expires > now.timestamp() and hmac.compare_digest(
        parts[2].encode("utf-8", "replace"),
        _signature(sign, user, expires).encode(),
    )
