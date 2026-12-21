"""Auth domain errors → RFC 9457 problems (21_MULTI_USER.md §9.4).

The auth package raises domain errors and never imports FastAPI; this module
is the one place they become HTTP. Also owns the ``Cache-Control: no-store``
decoration for sensitive auth responses (§4.9) — applied by the routes, but
named here so there is exactly one definition of "sensitive".
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse

from ghsci.api.errors import ProblemError, problem_error_handler
from ghsci.auth.errors import (
    InvalidAccessTokenError,
    InvalidCredentialsError,
    PasswordPolicyError,
    RateLimitedError,
)
from ghsci.storage.interfaces.identity import (
    AuthStoreUnavailableError,
    TooManyAccessTokensError,
    UserDeletingError,
)

#: §4.9 — every response that can carry a secret, a session transition or
#: account state gets this header. Browsers and shared caches must never
#: retain them.
NO_STORE = "no-store"


def no_store(response: Response) -> None:
    """Mark ``response`` as never to be stored (:data:`NO_STORE`)."""
    response.headers["Cache-Control"] = NO_STORE


class AuthRequiredProblem(ProblemError):
    """The generic 401 — one byte-identical shape for missing session,
    unknown email, wrong password, disabled account and bad TOTP code
    (§4.8: the response must never say which)."""

    http_status = 401
    problem_code = "invalid_credentials"
    problem_title = "Authentication required or credentials invalid"
    problem_detail = "Sign in to continue."


class InvalidAccessTokenProblem(AuthRequiredProblem):
    """The same generic 401 for a bearer token — unknown, wrong, revoked,
    expired, or its owner disabled — with the RFC 6750 challenge a client
    library reads, and a detail that does not tell a script to sign in."""

    problem_detail = (
        "The access token is not valid: it may have expired or been revoked."
    )
    problem_detail_variant = "token"

    def problem_headers(self) -> dict[str, str]:
        return {"WWW-Authenticate": 'Bearer error="invalid_token"'}


class AmbiguousCredentialsProblem(ProblemError):
    """A request that carries an access token AND the session cookie (§4.10).

    Refused rather than resolved, whichever one is valid: acting on the cookie
    would put a token request under the browser's rules, and acting on the
    token would leave a browser's ambient cookie riding a request nobody
    vetted for it. RFC 6750's ``invalid_request`` covers "more than one method
    for including an access token"."""

    http_status = 400
    problem_code = "ambiguous_credentials"
    problem_title = "Two credentials sent"
    problem_detail = (
        "Send an access token or a session cookie, not both: a script sends only "
        "the token."
    )

    def problem_headers(self) -> dict[str, str]:
        return {"WWW-Authenticate": 'Bearer error="invalid_request"'}


class TokenNotAcceptedProblem(ProblemError):
    """A valid access token on an operation no scope names: token management,
    passwords, TOTP, administration, and any route not yet classified."""

    http_status = 403
    problem_code = "token_not_accepted"
    problem_title = "Access tokens cannot be used here"
    problem_detail = (
        "This operation needs a signed-in browser session; no access token can "
        "perform it."
    )


class InsufficientScopeProblem(ProblemError):
    """A valid access token whose scopes do not include the one the operation
    needs. ``context.required_scope`` names it, as RFC 6750's challenge does."""

    http_status = 403
    problem_code = "insufficient_scope"
    problem_title = "Access token scope too narrow"
    problem_detail = (
        "This access token's scopes do not include {required_scope}; create a "
        "token that has it."
    )

    def __init__(self, required_scope: str) -> None:
        super().__init__(f"needs {required_scope}")
        self.required_scope = required_scope

    def problem_context(self) -> dict[str, Any]:
        return {"required_scope": self.required_scope}

    def problem_headers(self) -> dict[str, str]:
        return {
            "WWW-Authenticate": (
                f'Bearer error="insufficient_scope", scope="{self.required_scope}"'
            )
        }


class PasswordRequiredProblem(ProblemError):
    """Creating an access token re-authenticates, and an account that signs in
    only with Google or GitHub has no password to do it with (and, not being an
    administrator, no authenticator)."""

    http_status = 403
    problem_code = "password_required"
    problem_title = "Password required"
    problem_detail = (
        "This account signs in with Google or GitHub only, so it has no password "
        "to confirm a new access token with. Ask an administrator for a link to "
        "set one."
    )


class TokenLimitProblem(ProblemError):
    http_status = 409
    problem_code = "token_limit_reached"
    problem_title = "Too many access tokens"
    problem_detail = (
        "This account has as many access tokens as it may hold; revoke one first."
    )


class TokenNotFoundProblem(ProblemError):
    """One shape for unknown, already revoked and another account's token."""

    http_status = 404
    problem_code = "token_not_found"
    problem_title = "Access token not found"
    problem_detail = "No access token of yours has this id."


class RateLimitedProblem(ProblemError):
    http_status = 429
    problem_code = "rate_limited"
    problem_title = "Too many attempts"
    problem_detail = "Retry after the indicated delay."

    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"retry after {retry_after_s}s")
        self.retry_after_s = retry_after_s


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


class SignupLinkInvalidProblem(ProblemError):
    """Every refused sign-up confirmation, one shape: unknown, used, replaced
    or expired link, a wrong password, an approval no longer live, or an
    account that already exists for the address (§4.5) — so the endpoint is
    not an oracle."""

    http_status = 404
    problem_code = "signup_link_invalid"
    problem_title = "Sign-up link not valid"
    problem_detail = (
        "The password doesn't match the one you chose, or this link has "
        "expired or was already used. If you already confirmed, "
        "sign in with your email and password. Otherwise, create your account "
        "again."
    )


class ResetLinkInvalidProblem(ProblemError):
    """Every refused password reset, one shape: a link that is unknown,
    expired or used, or whose account changed since it was sent (§4.5)."""

    http_status = 404
    problem_code = "reset_link_invalid"
    problem_title = "Reset link not valid"
    problem_detail = (
        "This link has expired or was already used. Ask for a new one from "
        "the sign-in page."
    )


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


class RecentSignInRequiredProblem(ProblemError):
    """An account with no password and no authenticator, whose sign-in is too
    old for the action. A fresh sign-in with its provider is the only
    re-authentication it can give."""

    http_status = 403
    problem_code = "recent_sign_in_required"
    problem_title = "Recent sign-in required"
    problem_detail = "Sign out, sign in again, and retry."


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
    retry_after_s = 10


async def auth_store_unavailable_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    """The same 503 on every route, not only those that translate the error:
    an admin route reading the store without a translator answered the 500
    catch-all."""
    return await problem_error_handler(request, AuthUnavailableProblem())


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
    """Wrap a route body: domain errors out, problems raised."""

    try:
        yield
    except InvalidAccessTokenError as exc:
        raise InvalidAccessTokenProblem() from exc
    except InvalidCredentialsError as exc:
        raise AuthRequiredProblem() from exc
    except TooManyAccessTokensError as exc:
        raise TokenLimitProblem() from exc
    except UserDeletingError as exc:
        # From a public credential path the frozen account is indistinguishable
        # from an absent/disabled one. Administration gets a separate 409.
        raise AuthRequiredProblem() from exc
    except RateLimitedError as exc:
        raise RateLimitedProblem(exc.retry_after_s) from exc
    except PasswordPolicyError as exc:
        raise PasswordPolicyProblem(exc.reason) from exc
    except AuthStoreUnavailableError as exc:
        raise AuthUnavailableProblem() from exc
