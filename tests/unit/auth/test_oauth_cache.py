"""Tier 2 — bounded OAuth JWKS cache and transport ownership."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

from ghsci.auth.oauth import OAuthService, ProviderMetadata, _jwks_ttl_seconds
from ghsci.settings.deployment import AuthSettings

pytestmark = pytest.mark.unit

_ISSUER = "https://issuer.example"
_CLIENT_ID = "client-id"


def _settings() -> AuthSettings:
    return AuthSettings(
        mode="enforced",
        secret_key="s" * 32,
        totp_encryption_keys="v1:dGVzdC10b3RwLWtleQ==",
        public_base_url="https://app.example",
        google_client_id=_CLIENT_ID,
        google_client_secret="secret",
    )


def _metadata() -> ProviderMetadata:
    return ProviderMetadata(
        name="google",
        authorize_url="https://issuer.example/authorize",
        token_url="https://issuer.example/token",
        scopes="openid email",
        issuer=_ISSUER,
        jwks_url="https://issuer.example/jwks",
    )


def _id_token(key: RSAKey, *, kid: str, nonce: str = "nonce") -> str:
    now = datetime.now(UTC)
    return jwt.encode(
        {"alg": "RS256", "kid": kid},
        {
            "iss": _ISSUER,
            "aud": _CLIENT_ID,
            "sub": "subject",
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "iat": int(now.timestamp()),
            "email": "member@example.org",
            "email_verified": True,
            "nonce": nonce,
        },
        key,
    )


def test_cache_control_max_age_accounts_for_age_and_no_cache() -> None:
    assert (
        _jwks_ttl_seconds(
            httpx.Headers({"Cache-Control": 'public, max-age="120"', "Age": "20"})
        )
        == 100
    )
    assert _jwks_ttl_seconds(httpx.Headers({"Cache-Control": "no-cache"})) == 0
    assert _jwks_ttl_seconds(httpx.Headers({"Cache-Control": "max-age=999999"})) == (
        24 * 60 * 60
    )


def test_jwks_cache_expires_at_the_provider_deadline() -> None:
    key = RSAKey.generate_key(2048, parameters={"kid": "key-1"})
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"keys": [key.as_dict(private=False)]},
            headers={"Cache-Control": "max-age=60", "Age": "20"},
            request=request,
        )

    clock = [0.0]
    client = httpx.Client(transport=httpx.MockTransport(handler))
    service = OAuthService(
        _settings(),
        http_client=client,
        metadata={"google": _metadata()},
        clock=lambda: clock[0],
    )
    service._jwks(_metadata())  # noqa: SLF001 - cache contract under test
    clock[0] = 39.0
    service._jwks(_metadata())  # noqa: SLF001
    assert calls == 1
    clock[0] = 40.0
    service._jwks(_metadata())  # noqa: SLF001
    assert calls == 2
    service.close()
    assert not client.is_closed
    client.close()


def test_signature_failure_forces_exactly_one_rotation_refresh() -> None:
    old = RSAKey.generate_key(2048, parameters={"kid": "old"})
    new = RSAKey.generate_key(2048, parameters={"kid": "new"})
    current: list[RSAKey] = [old]
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"keys": [current[0].as_dict(private=False)]},
            headers={"Cache-Control": "max-age=3600"},
            request=request,
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    meta = _metadata()
    service = OAuthService(_settings(), http_client=client, metadata={"google": meta})
    first = service._identity_from_id_token(  # noqa: SLF001
        meta, {"id_token": _id_token(old, kid="old")}, nonce="nonce"
    )
    assert first.provider_account_id == "subject"

    current[0] = new
    rotated = service._identity_from_id_token(  # noqa: SLF001
        meta, {"id_token": _id_token(new, kid="new")}, nonce="nonce"
    )
    assert rotated.provider_account_id == "subject"
    assert calls == 2
    client.close()


def test_close_releases_only_an_owned_http_client() -> None:
    injected = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(500))
    )
    borrowed = OAuthService(_settings(), http_client=injected)
    borrowed.close()
    assert not injected.is_closed
    injected.close()

    owned = OAuthService(_settings())
    client: Any = owned._client  # noqa: SLF001 - ownership contract under test
    owned.close()
    assert client.is_closed
