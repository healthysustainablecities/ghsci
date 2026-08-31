"""Fail-closed security invariants for an enabled auth deployment.

The individual settings models deliberately remain independently constructible:
tests and offline tools use partial settings, while these rules depend on the
relationship between auth, mail, and the canonical browser origin.  The
production composition root calls this module before opening a database or an
HTTP client.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from ghsci.settings.deployment import AuthSettings, MailSettings

PRODUCTION_SESSION_COOKIE = "__Host-ghsci_session"


def _is_loopback(host: str | None) -> bool:
    """Recognise loopback without DNS, which would make startup network-bound."""

    if host is None:
        return False
    candidate = host.rstrip(".").lower()
    if candidate == "localhost" or candidate.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(candidate.strip("[]")).is_loopback
    except ValueError:
        return False


def _canonical_origin(raw_url: str) -> tuple[str, str]:
    """Return ``(scheme, host)`` after proving the URL is an origin, not a URL.

    OAuth callbacks, origin checks, and invitation links must derive from one
    operator-owned origin.  Accepting credentials, a path, query, or fragment
    here makes those consumers disagree about what the canonical base means.
    """

    parsed = urlsplit(raw_url)
    if parsed.scheme not in {"http", "https"} or parsed.hostname is None:
        raise ValueError(
            "GHSCI_AUTH__PUBLIC_BASE_URL must be an absolute http(s) origin"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("GHSCI_AUTH__PUBLIC_BASE_URL must not contain credentials")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError(
            "GHSCI_AUTH__PUBLIC_BASE_URL must contain only an origin "
            "(no path, query, or fragment)"
        )
    return parsed.scheme, parsed.hostname


def validate_auth_deployment(auth: AuthSettings, mail: MailSettings) -> None:
    """Validate active auth transport settings before runtime construction.

    Local HTTP remains available for development.  A non-loopback deployment
    is HTTPS-only and uses the browser-enforced ``__Host-`` session-cookie
    contract.  SMTP invitation delivery additionally needs an absolute HTTPS
    link, except for an explicitly unencrypted, loopback-only mail catcher.
    """

    if auth.mode == "disabled":
        return

    provider_pairs = {
        "Google": (auth.google_client_id, auth.google_client_secret),
        "GitHub": (auth.github_client_id, auth.github_client_secret),
    }
    configured_provider = False
    for provider, (client_id, client_secret) in provider_pairs.items():
        id_present = bool(client_id and client_id.strip())
        secret_value = (
            client_secret.get_secret_value() if client_secret is not None else None
        )
        secret_present = bool(secret_value and secret_value.strip())
        if (client_id is not None and not id_present) or (
            client_secret is not None and not secret_present
        ):
            raise ValueError(f"{provider} OAuth credentials must not be empty")
        if id_present != secret_present:
            raise ValueError(
                f"{provider} OAuth requires both client id and client secret"
            )
        configured_provider = configured_provider or id_present

    raw_origin = str(auth.public_base_url) if auth.public_base_url is not None else None
    if (configured_provider or mail.mode == "smtp") and raw_origin is None:
        raise ValueError(
            "GHSCI_AUTH__PUBLIC_BASE_URL is required when OAuth or SMTP "
            "invitation delivery is enabled"
        )

    if raw_origin is None:
        return

    scheme, host = _canonical_origin(raw_origin)
    loopback = _is_loopback(host)

    if not loopback and scheme != "https":
        raise ValueError("GHSCI_AUTH__PUBLIC_BASE_URL must use HTTPS outside localhost")
    if scheme == "https" and not auth.cookie_secure:
        raise ValueError("HTTPS authentication requires auth.cookie_secure=true")
    if scheme == "http" and auth.cookie_secure:
        raise ValueError(
            "HTTP localhost authentication requires auth.cookie_secure=false "
            "or the browser will discard the session cookie"
        )
    if not loopback and auth.cookie_name != PRODUCTION_SESSION_COOKIE:
        raise ValueError(
            "Production authentication requires auth.cookie_name='__Host-ghsci_session'"
        )

    if mail.mode != "smtp":
        return
    if mail.transport == "plain_dev":
        if not _is_loopback(mail.host) or not loopback:
            raise ValueError(
                "mail.transport='plain_dev' is restricted to a loopback SMTP "
                "host and loopback public_base_url"
            )
    elif scheme != "https":
        raise ValueError("SMTP invitation links require an HTTPS public_base_url")
