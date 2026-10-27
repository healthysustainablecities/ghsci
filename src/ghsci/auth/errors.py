"""Domain errors for the auth package.

HTTP-free by design (21_MULTI_USER.md layering): ``api/auth_errors.py`` maps
these onto RFC 9457 problems. The storage-tier errors
(``AuthStoreUnavailableError``, ``LastActiveAdminError``, …) live with the
port in ``storage/interfaces/identity.py``; these are the *flow* errors.
"""

from __future__ import annotations


class AuthError(Exception):
    """Base for auth domain errors."""

    code = "auth_error"


class InvalidCredentialsError(AuthError):
    """The generic login failure — deliberately one error for unknown email,
    wrong password, disabled account and bad TOTP code, so no response
    distinguishes them (§4.8 timing + enumeration)."""

    code = "invalid_credentials"


class RateLimitedError(AuthError):
    """Too many attempts, or the hashing semaphore timed out (§4.8)."""

    code = "rate_limited"

    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"retry after {retry_after_s}s")
        self.retry_after_s = retry_after_s


class PasswordPolicyError(AuthError):
    """The candidate password fails §4.8: too short, too long, or on the
    compromised-password blocklist. ``reason`` is safe to show the user."""

    code = "password_policy"

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidAccessTokenError(AuthError):
    """A personal access token that resolves to nothing usable (§4.10).

    The caller always sees the one generic 401. ``reason`` and the ids are for
    the audit trail only — they say which token and whose, when the public id
    named a real row, so a guess against a known token is visible to its owner
    and the operator without being visible to the guesser.
    """

    code = "invalid_credentials"

    def __init__(
        self,
        reason: str,
        *,
        token_id: str | None = None,
        user_id: str | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.token_id = token_id
        self.user_id = user_id
