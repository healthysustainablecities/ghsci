"""Auth domain errors → RFC 9457 problems (21_MULTI_USER.md §9.4).

The auth package raises domain errors and never imports FastAPI; this module
is the one place they become HTTP. Also owns the ``Cache-Control: no-store``
decoration for sensitive auth responses (§4.9) — applied by the routes, but
named here so there is exactly one definition of "sensitive".
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from ghsci.api.errors import ProblemError
from ghsci.auth.errors import (
    InvalidCredentialsError,
    InvalidTokenError,
    NotPermittedError,
    PasswordPolicyError,
    RateLimitedError,
)
from ghsci.storage.interfaces.identity import (
    AuthStoreUnavailableError,
    UserDeletingError,
)

#: §4.9 — every response that can carry a secret, a session transition or
#: account state gets this header. Browsers and shared caches must never
#: retain them.
NO_STORE = "no-store"


class AuthRequiredProblem(ProblemError):
    """The generic 401 — one byte-identical shape for missing session,
    unknown email, wrong password, disabled account and bad TOTP code
    (§4.8: the response must never say which)."""

    http_status = 401
    problem_code = "invalid_credentials"
    problem_title = "Authentication required or credentials invalid"
    problem_detail = "Sign in to continue."


class RateLimitedProblem(ProblemError):
    http_status = 429
    problem_code = "rate_limited"
    problem_title = "Too many attempts"
    problem_detail = "Retry after the indicated delay."

    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"retry after {retry_after_s}s")
        self._retry_after_s = retry_after_s

    def problem_headers(self) -> dict[str, str]:
        return {"Retry-After": str(self._retry_after_s)}


class PasswordPolicyProblem(ProblemError):
    http_status = 400
    problem_code = "password_policy"
    problem_title = "Password does not meet the policy"


class InvalidInviteProblem(ProblemError):
    """The probe's 404 — one shape for unknown, expired, revoked and
    already-redeemed tokens, so the endpoint is not an oracle (§4.5)."""

    http_status = 404
    problem_code = "invite_not_found"
    problem_title = "Invite not found"
    problem_detail = (
        "This invite link is not valid. It may have expired or already been "
        "used; ask an administrator for a new one."
    )


class InvalidInviteAcceptProblem(InvalidInviteProblem):
    """The accept endpoint's 400 — same one-shape rule, different status
    (§9.4: probe is a lookup, accept is a submission)."""

    http_status = 400
    problem_code = "invalid_token"
    problem_title = "Invite token invalid"


class NotPermittedProblem(ProblemError):
    http_status = 403
    problem_code = "not_permitted"
    problem_title = "Not permitted"
    problem_detail = "This action requires administrator privileges."


class RecentMfaRequiredProblem(ProblemError):
    """A valid administrator session whose assurance is too old for the action."""

    http_status = 403
    problem_code = "recent_mfa_required"
    problem_title = "Recent authentication required"
    problem_detail = (
        "This administrative action requires recent authentication; verify "
        "your authenticator again and retry."
    )


class TotpAlreadyEnrolledProblem(ProblemError):
    http_status = 409
    problem_code = "totp_already_enrolled"
    problem_title = "TOTP already enrolled"
    problem_detail = (
        "A confirmed authenticator already exists for this account; recovery "
        "goes through an administrator re-invite."
    )


class AuthUnavailableProblem(ProblemError):
    """503, never 401 (§4.2): "the identity store is down" must be
    distinguishable from "wrong password" — for the operator, not the
    attacker."""

    http_status = 503
    problem_code = "auth_unavailable"
    problem_title = "Authentication temporarily unavailable"
    problem_detail = "The identity store cannot be reached; retry shortly."

    def problem_headers(self) -> dict[str, str]:
        return {"Retry-After": "10"}


class ProjectApisUnavailableProblem(ProblemError):
    """Bootstrap mode (§4.0): the project surface is deliberately offline
    while the cutover runs — reads and writes alike."""

    http_status = 503
    problem_code = "bootstrap_maintenance"
    problem_title = "Service in maintenance"
    problem_detail = (
        "The application is completing its multi-user cutover; project APIs "
        "are temporarily unavailable."
    )


@contextmanager
def translate_auth_errors() -> Iterator[None]:
    """Wrap a route body: domain errors out, problems raised.

    The accept path passes ``InvalidTokenError`` through here too — routes
    that need the 400 variant catch it themselves first.
    """

    try:
        yield
    except InvalidCredentialsError as exc:
        raise AuthRequiredProblem() from exc
    except UserDeletingError as exc:
        # From a public credential path the frozen account is indistinguishable
        # from an absent/disabled one. Administration gets a separate 409.
        raise AuthRequiredProblem() from exc
    except RateLimitedError as exc:
        raise RateLimitedProblem(exc.retry_after_s) from exc
    except PasswordPolicyError as exc:
        raise PasswordPolicyProblem(exc.reason) from exc
    except InvalidTokenError as exc:
        raise InvalidInviteProblem() from exc
    except NotPermittedError as exc:
        raise NotPermittedProblem() from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc
