"""``/api/v1/auth/tokens`` — the signed-in user's personal access tokens (§4.10).

A token lets a script or a notebook call the API without a browser: it acts as
its user, narrowed by its scopes (``api/token_scopes.py``). Only a browser
session manages them — ``CurrentUserDep`` refuses a bearer credential — and
creating one re-authenticates the way the account can:

- an administrator, with a TOTP verification inside the recent-MFA window,
  as every sensitive administration does (§4.9);
- an account with a password, by typing it, as a password change does;
- an account with neither (Google or GitHub only) cannot: there is no recent
  re-authentication it can give, and the session alone is not one.

The raw token is in the creation response and nowhere else, ever; the list
shows its public prefix so a leaked one can be matched to its row.

Every handler is a plain ``def``: the password check is Argon2, and the store
is SQLite, both of which must stay off the event loop.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from ghsci.api.auth_dependencies import (
    AuthRuntime,
    CurrentUserDep,
    Identity,
    get_auth_runtime,
)
from ghsci.api.auth_errors import (
    NO_STORE,
    AuthUnavailableProblem,
    PasswordRequiredProblem,
    RecentMfaRequiredProblem,
    TokenNotFoundProblem,
    translate_auth_errors,
)
from ghsci.auth.audit import audit
from ghsci.auth.errors import InvalidCredentialsError
from ghsci.auth.sessions import utcnow
from ghsci.auth.tokens import TOKEN_PREFIX, TOKEN_SCOPES
from ghsci.storage.interfaces.identity import (
    AccessTokenScope,
    AuthUser,
    PersonalAccessToken,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

#: How creating a token re-authenticates this account (see the module doc).
Reauthentication = Literal["authenticator", "password", "unavailable"]


# --- wire models -----------------------------------------------------


class TokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    """What the token is for, so the list can tell tokens apart."""
    scopes: list[AccessTokenScope] = Field(min_length=1)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    """Days until it expires, at most ``auth.access_token_max_ttl_days``; null
    is the default lifetime (``auth.access_token_default_ttl_days``, 90)."""
    current_password: str | None = None
    """Required for an account with a password. An administrator re-verifies
    their authenticator instead, and this is ignored."""

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped


class TokenOut(BaseModel):
    """A token as listed: never the token itself."""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    prefix: str
    """``ghsci_pat_`` and the public id: the start of the token, which is not
    secret, so a leaked token can be found in this list."""
    scopes: list[AccessTokenScope]
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    """Recorded at most every 15 minutes, so a busy script is not one write
    per request."""
    expired: bool


class TokenCreated(TokenOut):
    token: str
    """The token, shown this once. The server keeps only a keyed hash of it."""


class TokenList(BaseModel):
    """The account's tokens, and what the creation form needs to ask."""

    model_config = ConfigDict(extra="forbid")

    items: list[TokenOut]
    scopes: list[AccessTokenScope]
    default_expires_in_days: int
    max_expires_in_days: int
    reauthentication: Reauthentication


# --- helpers ---------------------------------------------------------


def _runtime(request: Request) -> AuthRuntime:
    runtime = get_auth_runtime(request)
    if runtime is None:
        raise AuthUnavailableProblem()
    return runtime


def _client_ip(request: Request) -> str:
    return request.client.host if request.client is not None else "unknown"


def _reauthentication(user: AuthUser) -> Reauthentication:
    if user.role == "admin":
        return "authenticator"
    if user.password_hash is not None:
        return "password"
    return "unavailable"


def _out(token: PersonalAccessToken, now: datetime) -> TokenOut:
    return TokenOut(
        id=token.id,
        name=token.name,
        prefix=f"{TOKEN_PREFIX}{token.public_id}",
        scopes=list(token.scopes),
        created_at=token.created_at,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        expired=token.expires_at <= now,
    )


def _reauthenticate(
    runtime: AuthRuntime,
    request: Request,
    identity: Identity,
    password: str | None,
    now: datetime,
) -> None:
    """The recent re-authentication this account can give, or a refusal.

    The password path charges the login buckets before Argon2 and records a
    wrong guess against them, exactly as ``POST /auth/totp/verify`` does: a
    stolen session cannot be used to guess the password at will.
    """

    user = identity.user
    kind = _reauthentication(user)
    if kind == "authenticator":
        if not runtime.sessions.has_recent_mfa(identity.session, now=now):
            raise RecentMfaRequiredProblem()
        return
    if kind == "unavailable":
        raise PasswordRequiredProblem()
    assert user.password_hash is not None
    if password is None:
        raise InvalidCredentialsError()
    source = _client_ip(request)
    runtime.limiter_source.reserve(source, now)
    runtime.limiter_account.reserve(user.email_normalized, now)
    if not runtime.passwords.verify(user.password_hash, password):
        runtime.limiter_account.record_failure(user.email_normalized, now)
        runtime.limiter_source.record_failure(source, now)
        audit(
            "auth.token.create",
            outcome="failure",
            request=request,
            actor_id=str(user.id),
            reason="password",
        )
        raise InvalidCredentialsError()
    runtime.limiter_account.record_success(user.email_normalized)


# --- routes ----------------------------------------------------------


@router.get("/tokens", response_model=TokenList)
def list_tokens(
    request: Request, response: Response, identity: CurrentUserDep
) -> TokenList:
    runtime = _runtime(request)
    now = utcnow()
    with translate_auth_errors(), runtime.store.repository() as repo:
        tokens = repo.list_access_tokens(identity.user.id)
    response.headers["Cache-Control"] = NO_STORE
    return TokenList(
        items=[_out(token, now) for token in tokens],
        scopes=list(TOKEN_SCOPES),
        default_expires_in_days=runtime.settings.access_token_default_ttl_days,
        max_expires_in_days=runtime.settings.access_token_max_ttl_days,
        reauthentication=_reauthentication(identity.user),
    )


@router.post("/tokens", status_code=201, response_model=TokenCreated)
def create_token(
    body: TokenCreate,
    request: Request,
    response: Response,
    identity: CurrentUserDep,
) -> TokenCreated:
    """Create a token, after re-authenticating; the response is the only place
    it will ever appear."""

    runtime = _runtime(request)
    now = utcnow()
    try:
        expires_at = runtime.tokens.expires_at(body.expires_in_days, now=now)
    except ValueError as exc:
        raise RequestValidationError(
            [
                {
                    "type": "value_error",
                    "loc": ("body", "expires_in_days"),
                    "msg": str(exc),
                    "input": body.expires_in_days,
                }
            ]
        ) from exc
    with translate_auth_errors():
        runtime.limiter_token_create.record(str(identity.user.id), now)
        _reauthenticate(runtime, request, identity, body.current_password, now)
        with runtime.store.repository() as repo:
            token, raw = runtime.tokens.issue(
                repo,
                identity.user,
                name=body.name,
                scopes=body.scopes,
                now=now,
                expires_at=expires_at,
            )
    audit(
        "auth.token.create",
        request=request,
        actor_id=str(identity.user.id),
        token_id=token.id,
        scopes=" ".join(token.scopes),
    )
    response.headers["Cache-Control"] = NO_STORE
    return TokenCreated(**_out(token, now).model_dump(), token=raw)


@router.delete("/tokens/{token_id}", status_code=204)
def revoke_token(
    token_id: str, request: Request, response: Response, identity: CurrentUserDep
) -> Response:
    """Revoke one of the caller's tokens; its next request is refused. One 404
    for an unknown id, one already revoked and another account's."""

    runtime = _runtime(request)
    with translate_auth_errors(), runtime.store.repository() as repo:
        revoked = repo.revoke_access_token(identity.user.id, token_id, at=utcnow())
    if not revoked:
        raise TokenNotFoundProblem()
    audit(
        "auth.token.revoke",
        request=request,
        actor_id=str(identity.user.id),
        token_id=token_id,
    )
    response.headers["Cache-Control"] = NO_STORE
    response.status_code = 204
    return response
