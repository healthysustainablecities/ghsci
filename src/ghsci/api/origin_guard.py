"""The §4.3 CSRF posture: ``Origin`` / ``Sec-Fetch-Site`` on mutating methods.

``SameSite=Lax`` already blocks cross-site POST cookie attachment on every
supported browser; this check is the second layer, and the two together are
why there is deliberately no double-submit token. Exact semantics (one
source of truth for the §11 matrix):

- mutating method + ``Sec-Fetch-Site`` present and not ``same-origin``/
  ``none`` → **403**;
- otherwise mutating + ``Origin`` present and ≠ the deployment's own origin
  (``public_base_url`` when set, else the request ``Host``) → **403**;
- a request carrying neither header (curl, tests, server-side clients)
  passes — CSRF is a browser attack and every supported browser sends
  ``Sec-Fetch-Site``.

One residual is accepted and documented rather than hidden: ``Lax`` still
sends the cookie on cross-site **top-level GET navigations**, and §8.3 names
GET routes that write (indicator-catalog sync, layers-manifest build). Those
writes are server-derived cache refreshes carrying no attacker-controlled
data — byte-identical to a legitimate poll. Every request that changes
*user* state uses a mutating method, which this guard covers. If you are
adding a GET route that writes, ask the §4.3 question first.

Installed in every auth mode, ``disabled`` included (``api/app.py``): with no
session cookie to ride on, a cross-site request there needs nothing at all, so
that is the mode where this check is the whole defence against a web page
driving the API through the local user's browser.

Registered as pure ASGI middleware (not ``BaseHTTPMiddleware``) so the
rejection path allocates nothing per request on the happy path.
"""

from __future__ import annotations

import json
from typing import Any, Final
from urllib.parse import urlsplit

from ghsci.api.problem_types import problem_type

#: The methods this guard refuses cross-origin. ``openapi`` documents its 403 on
#: exactly these, so the contract and the guard read one set.
MUTATING_METHODS: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_ALLOWED_FETCH_SITES = frozenset({"same-origin", "none"})

_REJECTION_BODY = json.dumps(
    {
        "type": problem_type("cross_origin_rejected"),
        "title": "Cross-origin request rejected",
        "status": 403,
        "code": "cross_origin_rejected",
        "detail": "Mutating requests must originate from this application.",
    }
).encode()


def _header(scope: dict[str, Any], name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key == name:
            decoded: str = value.decode("latin-1")
            return decoded
    return None


def _expected_origin(scope: dict[str, Any], public_base_url: str | None) -> str | None:
    if public_base_url is not None:
        parts = urlsplit(public_base_url)
        return f"{parts.scheme}://{parts.netloc}".lower()
    host = _header(scope, b"host")
    if host is None:
        return None
    scheme = scope.get("scheme", "http")
    return f"{scheme}://{host}".lower()


def _is_cross_origin(scope: dict[str, Any], public_base_url: str | None) -> bool:
    fetch_site = _header(scope, b"sec-fetch-site")
    if fetch_site is not None:
        return fetch_site.lower() not in _ALLOWED_FETCH_SITES
    origin = _header(scope, b"origin")
    if origin is None:
        return False
    expected = _expected_origin(scope, public_base_url)
    # No Host to compare against ⇒ fail closed: a browser sent Origin but the
    # request has no resolvable own-origin, which is not a shape same-origin
    # traffic produces.
    return expected is None or origin.lower() != expected


class OriginGuardMiddleware:
    """ASGI wrapper rejecting cross-site mutating requests with 403."""

    def __init__(self, app: Any, *, public_base_url: str | None) -> None:
        self._app = app
        self._public_base_url = public_base_url

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if (
            scope["type"] == "http"
            and scope.get("method", "GET").upper() in MUTATING_METHODS
            and _is_cross_origin(scope, self._public_base_url)
        ):
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/problem+json"),
                        (b"content-length", str(len(_REJECTION_BODY)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": _REJECTION_BODY})
            return
        await self._app(scope, receive, send)
