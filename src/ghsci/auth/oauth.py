"""OAuth 2.0 / OIDC sign-in over a durable transaction store (§4.4, §4.6a).

Authlib owns the protocol work (PKCE challenge, token exchange, JWT
validation); this module owns the *state*, and it keeps that state in
``auth_oauth_transaction`` rather than a signed cookie, because a cookie is
not reliably single-use and handles concurrent tabs badly.

The two rules that shape everything here:

**Consume before exchange.** The callback atomically consumes the
transaction and COMMITS, and only then talks to the provider. A replay finds
``consumed_at`` set and dies — whether or not the first exchange succeeded.
If the exchange then fails, the transaction stays consumed and the user
restarts: a retried login costs one click, a replayable transaction is an
attack surface.

**No database transaction is ever held across provider I/O.** Network calls
happen strictly between the consume commit and the link/session commit. The
pool has four connections; parking one for the duration of a round trip to
Google would be a self-inflicted outage, and an instrumented test pins it.

Endpoints are pinned constants rather than fetched by OIDC discovery. Google's
are stable and documented, and pinning removes a network dependency from the
startup and login paths — a discovery outage would otherwise take sign-in
down. JWKS *is* fetched (keys rotate) and cached. Both are overridable so
tests can point the whole flow at a stub provider.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode

import httpx
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from joserfc import jwt
from joserfc.jwk import KeySet

from ghsci.auth.emails import normalize_email
from ghsci.auth.errors import AuthError
from ghsci.auth.linking import ProviderIdentity
from ghsci.auth.passwords import hash_token, hmac_value, new_token
from ghsci.settings.deployment import AuthSettings
from ghsci.storage.ids import AuthInviteId
from ghsci.storage.interfaces.identity import (
    IdentityRepository,
    OAuthProvider,
    OAuthTransaction,
)

#: A flow must complete inside this window; abandoned rows are swept.
TRANSACTION_TTL = timedelta(minutes=10)
_DEFAULT_JWKS_TTL_S = 5 * 60
_MAX_JWKS_TTL_S = 24 * 60 * 60


@dataclass(frozen=True)
class _CachedKeySet:
    keys: KeySet
    expires_at: float


def _jwks_ttl_seconds(headers: httpx.Headers) -> int:
    """Resolve provider cache headers without ever retaining keys unboundedly."""

    directives: dict[str, str | None] = {}
    for item in headers.get("cache-control", "").split(","):
        name, separator, value = item.strip().partition("=")
        if name:
            directives[name.lower()] = value.strip().strip('"') if separator else None
    if "no-store" in directives or "no-cache" in directives:
        return 0

    ttl: int | None = None
    raw_max_age = directives.get("max-age")
    if raw_max_age is not None:
        try:
            ttl = max(0, int(raw_max_age))
        except ValueError:
            ttl = None

    # RFC 9111 permits Expires as the older fallback. Only use it relative to
    # an explicit Date header, avoiding dependence on a skewed local wall clock.
    if ttl is None and headers.get("expires") and headers.get("date"):
        try:
            ttl = max(
                0,
                int(
                    (
                        parsedate_to_datetime(headers["expires"])
                        - parsedate_to_datetime(headers["date"])
                    ).total_seconds()
                ),
            )
        except (TypeError, ValueError, OverflowError):
            ttl = None

    if ttl is None:
        ttl = _DEFAULT_JWKS_TTL_S
    try:
        age = max(0, int(headers.get("age", "0")))
    except ValueError:
        age = 0
    return min(_MAX_JWKS_TTL_S, max(0, ttl - age))


def _unverifiable(cause: Exception | None = None) -> OAuthFlowError:
    """Every way an ID token can fail verification reports the SAME thing.

    A bad signature, a wrong issuer, a wrong audience, a replayed nonce and an
    unreachable JWKS are five different diagnoses, and telling them apart is
    exactly the oracle an attacker probing the endpoint wants. Built here so
    the sameness survives someone later "improving" one message.
    """

    error = OAuthFlowError("invalid_id_token", "Could not verify the sign-in.")
    if cause is not None:
        error.__cause__ = cause
    return error


def _exchange_failed(
    detail: str = "The provider rejected the sign-in.",
) -> OAuthFlowError:
    """A token exchange or profile read that did not yield a usable identity."""

    return OAuthFlowError("exchange_failed", detail)


class OAuthFlowError(AuthError):
    """Terminal OAuth failure. ``code`` becomes the ``/login?error=<code>``
    slug — the browser is mid-navigation, so every failure is a redirect."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ProviderMetadata:
    name: OAuthProvider
    authorize_url: str
    token_url: str
    scopes: str
    #: OIDC (Google): validate the ID token against these.
    issuer: str | None = None
    jwks_url: str | None = None
    #: Pinned so a provider (or an attacker who can influence the header)
    #: cannot talk us into "none" or a symmetric algorithm keyed by something
    #: we published — the classic JWT algorithm-confusion attack.
    id_token_algorithms: tuple[str, ...] = ("RS256",)
    #: OAuth2-only (GitHub): resolve identity through the REST API.
    user_url: str | None = None
    emails_url: str | None = None
    #: Extra query parameters on the authorize URL.
    extra_authorize_params: tuple[tuple[str, str], ...] = ()


GOOGLE = ProviderMetadata(
    name="google",
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    token_url="https://oauth2.googleapis.com/token",  # noqa: S106 - a URL
    scopes="openid email profile",
    issuer="https://accounts.google.com",
    jwks_url="https://www.googleapis.com/oauth2/v3/certs",
    # Always show the account chooser: someone already signed into a personal
    # Gmail would otherwise be signed in with it silently and refused.
    extra_authorize_params=(("prompt", "select_account"),),
)

GITHUB = ProviderMetadata(
    name="github",
    authorize_url="https://github.com/login/oauth/authorize",
    token_url="https://github.com/login/oauth/access_token",  # noqa: S106 - a URL
    # `user:email` is what makes the /user/emails call possible, which is the
    # only way to obtain a VERIFIED address from GitHub (§4.7).
    scopes="read:user user:email",
    user_url="https://api.github.com/user",
    emails_url="https://api.github.com/user/emails",
)

_DEFAULT_METADATA: dict[str, ProviderMetadata] = {"google": GOOGLE, "github": GITHUB}


@dataclass(frozen=True)
class StartedFlow:
    """What the start endpoint must turn into a response."""

    authorize_url: str
    #: Raw browser-binding value for the cookie; only its HMAC is stored.
    binding_value: str


@dataclass(frozen=True)
class CallbackResult:
    identity: ProviderIdentity
    invite_id: AuthInviteId | None
    next_path: str | None
    #: When the flow that produced this result began. Carried because the
    #: acceptance below authorises the invite BY ID, and a resend rotates the
    #: token without changing the id — so redemption is bound to the token
    #: generation the flow started with. See ``redeem_invite``.
    flow_started_at: datetime


class OAuthService:
    """Start and complete provider flows against the transaction store."""

    def __init__(
        self,
        settings: AuthSettings,
        *,
        http_client: httpx.Client | None = None,
        metadata: dict[str, ProviderMetadata] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if settings.secret_key is None:
            raise ValueError("OAuthService requires auth.secret_key")
        self._settings = settings
        self._secret = settings.secret_key.get_secret_value()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(timeout=10.0)
        self._clock = clock
        self._metadata = {**_DEFAULT_METADATA, **(metadata or {})}
        self._jwks_cache: dict[str, _CachedKeySet] = {}
        self._jwks_lock = threading.Lock()

    def close(self) -> None:
        """Release only the transport this service constructed itself."""

        if self._owns_client:
            self._client.close()

    # --- configuration -------------------------------------------------

    def credentials(self, provider: str) -> tuple[str, str] | None:
        """``(client_id, client_secret)`` when fully configured, else ``None``.
        A half-configured provider is treated as absent (§4.6a) — it must not
        appear in the capability list nor accept a start request."""

        settings = self._settings
        if provider == "google":
            pair = (settings.google_client_id, settings.google_client_secret)
        elif provider == "github":
            pair = (settings.github_client_id, settings.github_client_secret)
        else:
            return None
        if pair[0] is None or pair[1] is None:
            return None
        return pair[0], pair[1].get_secret_value()

    def _require_credentials(self, provider: str) -> tuple[str, str]:
        """Credentials, or the terminal error. Keeps the Optional unwrapping in
        ONE place instead of a ``type: ignore`` at each use, so a future caller
        that skips the check fails loudly rather than on ``None``."""

        credentials = self.credentials(provider)
        if credentials is None:
            raise OAuthFlowError("unknown_provider", f"{provider} is not configured")
        return credentials

    def configured_providers(self) -> list[str]:
        return [p for p in sorted(_DEFAULT_METADATA) if self.credentials(p) is not None]

    def redirect_uri(self, provider: str) -> str:
        """Derived from config, never from request headers (§4.4) — it must
        match the value registered with the provider byte-for-byte."""

        base = str(self._settings.public_base_url or "").rstrip("/")
        return f"{base}/api/v1/auth/oauth/{provider}/callback"

    # --- start ---------------------------------------------------------

    def start(
        self,
        repo: IdentityRepository,
        provider: str,
        *,
        invite_id: AuthInviteId | None,
        next_path: str | None,
        now: datetime,
    ) -> StartedFlow:
        client_id, _ = self._require_credentials(provider)
        meta = self._metadata[provider]

        state = new_token()
        verifier = new_token()
        binding = new_token()
        nonce = new_token() if meta.issuer else None

        repo.create_oauth_transaction(
            OAuthTransaction(
                state_hash=hash_token(state),
                provider=meta.name,
                browser_binding_hmac=hmac_value(self._secret, binding),
                pkce_verifier=verifier,
                oidc_nonce=nonce,
                invite_id=invite_id,
                next_path=next_path,
                created_at=now,
                expires_at=now + TRANSACTION_TTL,
            )
        )

        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": self.redirect_uri(provider),
            "scope": meta.scopes,
            "state": state,
            "code_challenge": create_s256_code_challenge(verifier),
            "code_challenge_method": "S256",
            **dict(meta.extra_authorize_params),
        }
        if nonce is not None:
            params["nonce"] = nonce
        return StartedFlow(
            authorize_url=f"{meta.authorize_url}?{urlencode(params)}",
            binding_value=binding,
        )

    # --- callback ------------------------------------------------------

    def callback(
        self,
        repo: IdentityRepository,
        provider: str,
        *,
        state: str,
        code: str,
        binding_value: str | None,
        now: datetime,
    ) -> CallbackResult:
        self._require_credentials(provider)

        # (1) Consume + commit. Everything below this line is network I/O with
        #     NO database transaction open.
        txn = repo.consume_oauth_transaction(hash_token(state), now=now)
        if txn is None:
            # Unknown, expired or replayed — one shape, no oracle.
            raise OAuthFlowError(
                "invalid_state", "This sign-in attempt has expired. Try again."
            )
        # Provider mix-up protection: the row remembers which provider issued
        # the flow, so a code minted by one cannot be redeemed at another's
        # callback (RFC 9700).
        if txn.provider != provider:
            raise OAuthFlowError("provider_mismatch", "Sign-in attempt did not match.")
        if binding_value is None or not secrets.compare_digest(
            txn.browser_binding_hmac, hmac_value(self._secret, binding_value)
        ):
            raise OAuthFlowError(
                "binding_mismatch",
                "This sign-in was started in a different browser session.",
            )

        # (2) Exchange the code, then (3) resolve a verified identity.
        tokens = self._exchange(provider, code, txn.pkce_verifier)
        identity = self._resolve_identity(provider, tokens, nonce=txn.oidc_nonce)
        return CallbackResult(
            identity=identity,
            invite_id=txn.invite_id,
            next_path=txn.next_path,
            # The row is already consumed and committed at this point — which
            # is exactly why the timestamp has to travel: deleting the row on
            # rotate cannot reach a flow that is mid-exchange.
            flow_started_at=txn.created_at,
        )

    # --- provider I/O --------------------------------------------------

    def _exchange(self, provider: str, code: str, verifier: str) -> dict[str, Any]:
        client_id, client_secret = self._require_credentials(provider)
        meta = self._metadata[provider]
        response = self._client.post(
            meta.token_url,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri(provider),
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": verifier,
            },
            headers={"Accept": "application/json"},
        )
        if response.status_code != 200:
            raise _exchange_failed()
        payload: dict[str, Any] = response.json()
        if "access_token" not in payload and "id_token" not in payload:
            raise _exchange_failed("The provider returned no token.")
        return payload

    def _resolve_identity(
        self, provider: str, tokens: dict[str, Any], *, nonce: str | None
    ) -> ProviderIdentity:
        meta = self._metadata[provider]
        if meta.issuer is not None:
            return self._identity_from_id_token(meta, tokens, nonce=nonce)
        return self._identity_from_github(meta, tokens)

    def _identity_from_id_token(
        self, meta: ProviderMetadata, tokens: dict[str, Any], *, nonce: str | None
    ) -> ProviderIdentity:
        raw = tokens.get("id_token")
        if not raw:
            raise _exchange_failed("The provider returned no ID token.")
        client_id, _ = self._require_credentials(meta.name)
        keys = self._jwks(meta)
        try:
            token = jwt.decode(raw, keys, algorithms=list(meta.id_token_algorithms))
        except Exception:  # noqa: BLE001 — rotation retry is deliberately broad
            # A provider can rotate keys before our cached max-age elapses.
            # Refresh exactly once, then fail with the same non-oracular error.
            try:
                token = jwt.decode(
                    raw,
                    self._jwks(meta, force_refresh=True, previous=keys),
                    algorithms=list(meta.id_token_algorithms),
                )
            except Exception as exc:  # noqa: BLE001 — any JOSE failure is terminal
                raise _unverifiable(exc) from exc
        claims = token.claims
        # `issuer` is non-None for every OIDC provider (checked by the caller
        # branch), but narrow it explicitly so the claim is never validated
        # against None — which would silently accept any issuer.
        issuer = meta.issuer
        assert issuer is not None
        registry = jwt.JWTClaimsRegistry(
            iss={"essential": True, "value": issuer},
            aud={"essential": True, "value": client_id},
            exp={"essential": True},
        )
        try:
            registry.validate(claims)
        except Exception as exc:  # noqa: BLE001
            raise _unverifiable(exc) from exc
        # The nonce binds this ID token to the transaction we started.
        if nonce is not None and claims.get("nonce") != nonce:
            raise _unverifiable()

        subject = claims.get("sub")
        if not subject:
            raise _unverifiable()
        # §4.7 rule 2: an unverified address is not an identity.
        email = claims.get("email")
        verified = bool(claims.get("email_verified"))
        return ProviderIdentity(
            provider=meta.name,
            provider_account_id=str(subject),
            email_normalized=(
                normalize_email(str(email)) if email and verified else None
            ),
            display_name=claims.get("name"),
        )

    def _identity_from_github(
        self, meta: ProviderMetadata, tokens: dict[str, Any]
    ) -> ProviderIdentity:
        access_token = tokens.get("access_token")
        if not access_token:
            raise _exchange_failed("The provider returned no token.")
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/vnd.github+json",
        }
        user = self._client.get(str(meta.user_url), headers=headers)
        if user.status_code != 200:
            raise _exchange_failed()
        profile = user.json()
        subject = profile.get("id")
        if subject is None:
            raise _exchange_failed("The provider returned no account id.")

        # /user requires no scope and its `email` may be null (private) or
        # unverified, so it is NEVER trusted for identity. Only a primary +
        # verified address from /user/emails counts (§4.7).
        emails = self._client.get(str(meta.emails_url), headers=headers)
        verified_primary: str | None = None
        if emails.status_code == 200:
            for entry in emails.json():
                if (
                    entry.get("primary")
                    and entry.get("verified")
                    and entry.get("email")
                ):
                    verified_primary = normalize_email(str(entry["email"]))
                    break
        return ProviderIdentity(
            provider=meta.name,
            provider_account_id=str(subject),
            email_normalized=verified_primary,
            display_name=profile.get("name") or profile.get("login"),
        )

    def _jwks(
        self,
        meta: ProviderMetadata,
        *,
        force_refresh: bool = False,
        previous: KeySet | None = None,
    ) -> KeySet:
        url = str(meta.jwks_url)
        with self._jwks_lock:
            now = self._clock()
            cached = self._jwks_cache.get(url)
            # Another callback may already have refreshed while this one was
            # waiting for the lock. Reuse that result instead of serializing a
            # thundering herd of redundant provider requests.
            if (
                force_refresh
                and previous is not None
                and cached is not None
                and cached.keys is not previous
            ):
                return cached.keys
            if not force_refresh and cached is not None and now < cached.expires_at:
                return cached.keys
            try:
                response = self._client.get(url)
                response.raise_for_status()
                key_set = KeySet.import_key_set(response.json())
            except Exception as exc:  # noqa: BLE001 — one public failure shape
                raise _unverifiable(exc) from exc
            self._jwks_cache[url] = _CachedKeySet(
                keys=key_set,
                expires_at=now + _jwks_ttl_seconds(response.headers),
            )
            return key_set
