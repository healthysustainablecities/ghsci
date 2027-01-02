"""The one place that names cookies and their flags (21_MULTI_USER.md §4.2).

Three cookies exist, all ``HttpOnly + SameSite=Lax + Path=/`` with no
``Domain`` (host-only):

- the **session** cookie — name from settings (`__Host-ghsci_session` in
  production, plain in dev, because ``__Host-`` requires ``Secure`` which
  ``http://localhost`` cannot carry);
- the **invite-flow** cookie — the §4.5 probe → OAuth handoff, minutes-lived;
- the **OAuth binding** cookie — the §4.6a transaction↔browser binding,
  minutes-lived.

The two helper cookies take the ``__Host-`` prefix on the same condition as the
session cookie does in production: when cookies are ``Secure``.

Pure data: this module never imports FastAPI. The API layer applies a
``CookieSpec`` to a response; domain code stays HTTP-free.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ghsci.settings.deployment import AuthSettings


def _flow_cookie_name(settings: AuthSettings, name: str) -> str:
    # ``__Host-`` makes the browser refuse the cookie unless it is Secure, has
    # Path=/ and no Domain, so another host of the same site cannot set it. It
    # requires Secure, which a development server on http cannot carry.
    return f"__Host-{name}" if settings.cookie_secure else name


def invite_flow_cookie_name(settings: AuthSettings) -> str:
    return _flow_cookie_name(settings, "ghsci_invite_flow")


def oauth_binding_cookie_name(settings: AuthSettings) -> str:
    return _flow_cookie_name(settings, "ghsci_oauth_binding")


#: Short-lived helper cookies (§4.5/§4.6a): long enough to finish a redirect
#: dance, short enough that an abandoned one is gone within minutes.
FLOW_COOKIE_MAX_AGE_S = 10 * 60


@dataclass(frozen=True)
class CookieSpec:
    """Everything ``Response.set_cookie`` needs, decided in one place."""

    key: str
    value: str
    max_age: int | None
    secure: bool
    httponly: bool = True
    samesite: Literal["lax"] = "lax"
    path: str = "/"


def session_cookie(
    settings: AuthSettings, raw_value: str, *, max_age_s: int
) -> CookieSpec:
    return CookieSpec(
        key=settings.cookie_name,
        value=raw_value,
        max_age=max_age_s,
        secure=settings.cookie_secure,
    )


def clear_session_cookie(settings: AuthSettings) -> CookieSpec:
    return CookieSpec(
        key=settings.cookie_name,
        value="",
        max_age=0,
        secure=settings.cookie_secure,
    )


def invite_flow_cookie(settings: AuthSettings, raw_value: str) -> CookieSpec:
    return CookieSpec(
        key=invite_flow_cookie_name(settings),
        value=raw_value,
        max_age=FLOW_COOKIE_MAX_AGE_S,
        secure=settings.cookie_secure,
    )


def clear_invite_flow_cookie(settings: AuthSettings) -> CookieSpec:
    return CookieSpec(
        key=invite_flow_cookie_name(settings),
        value="",
        max_age=0,
        secure=settings.cookie_secure,
    )


def oauth_binding_cookie(settings: AuthSettings, raw_value: str) -> CookieSpec:
    return CookieSpec(
        key=oauth_binding_cookie_name(settings),
        value=raw_value,
        max_age=FLOW_COOKIE_MAX_AGE_S,
        secure=settings.cookie_secure,
    )


def clear_oauth_binding_cookie(settings: AuthSettings) -> CookieSpec:
    return CookieSpec(
        key=oauth_binding_cookie_name(settings),
        value="",
        max_age=0,
        secure=settings.cookie_secure,
    )
