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


class InvalidTokenError(AuthError):
    """An invite token that is unknown, expired, revoked or already redeemed
    — one error, one shape, so the probe cannot be used as an oracle (§4.5)."""

    code = "invalid_token"


class NotPermittedError(AuthError):
    """The caller is authenticated but lacks the required privilege (admin
    surface, recent-MFA requirement)."""

    code = "not_permitted"
