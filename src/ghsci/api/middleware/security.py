"""Baseline security headers (per ``17_API_DESIGN.md`` "Security headers").

Applied to every response. The reverse proxy is responsible for
stripping ``Strict-Transport-Security`` from non-TLS deployments.

Three response classes get three different CSPs:

* **API** (``/api``, ``/api/*``, ``/openapi.json``) — ``default-src 'none'``.
  ``/openapi.json`` belongs here rather than with the docs: it is a JSON
  document, not a page that executes Swagger's bundle.
* **Docs** (``/docs``, ``/redoc``, ``/docs/oauth2-redirect``) — a per-route
  policy, because each page carries different inline content.
* **SPA** (everything else) — ``frame-ancestors 'none'`` and nothing more.
  The static shell ships its own policy in a ``<meta>`` tag with build-time
  hashes for its inline bootstrap script (SvelteKit ``csp.mode = 'hash'``),
  and browsers enforce the INTERSECTION of header and meta policies. A header
  carrying, say, ``script-src 'self'`` would therefore block the very script
  the meta tag whitelists. ``frame-ancestors`` is the one directive that is
  *ignored* when delivered via meta, so it is exactly what the header owes —
  it cannot intersect anything away, and clickjacking protection survives.
  ``X-Frame-Options: DENY`` below stays as legacy defence-in-depth.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

_BASE_HEADERS: tuple[tuple[str, str], ...] = (
    ("Strict-Transport-Security", "max-age=31536000; includeSubDomains"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    (
        "Permissions-Policy",
        (
            "accelerometer=(), camera=(), geolocation=(), gyroscope=(), "
            "magnetometer=(), microphone=(), payment=(), usb=()"
        ),
    ),
)
_DEFAULT_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
_SPA_CSP = "frame-ancestors 'none'"

# NOTE: this allows no inline script or style, while Swagger UI emits an inline
# <script> and ReDoc an inline <style> + <script>. So /docs and /redoc would be
# broken by their own policy — a pre-existing bug. It does not bite in practice
# because `server.enable_docs` is false on any reachable host, which was the
# chosen fix: not serving pages beats hashing the bundles they load. If they are
# ever turned on somewhere public, self-host the bundles and pin per-page hashes,
# splitting this constant per route at that point.
_DOCS_CSP = (
    "default-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "script-src 'self' https://cdn.jsdelivr.net; "
    "style-src 'self' https://cdn.jsdelivr.net; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "font-src 'self' data:"
)

_DOCS_POLICIES: dict[str, str] = {
    "/docs": _DOCS_CSP,
    "/redoc": _DOCS_CSP,
    # Previously absent, so the OAuth redirect page — which is also an inline
    # script — was being served the strict API policy.
    "/docs/oauth2-redirect": _DOCS_CSP,
}


def _is_api_path(path: str) -> bool:
    """``/api`` is matched exactly as well as by prefix: the bare path is a real
    request (the catch-all guard answers it) and ``startswith("/api/")`` alone
    would drop it into the SPA branch. ``/openapi.json`` counts as API — it is
    served data, not a page that runs Swagger's bundle."""
    return path == "/api" or path.startswith("/api/") or path == "/openapi.json"


def _csp_for(path: str, *, docs_enabled: bool) -> str:
    """Classify a request path into its CSP.

    ``docs_enabled`` matters because the docs paths stop being docs when the
    routes are not registered: with the SPA mounted at ``/``, a request for
    ``/docs`` then falls through to the shell. Handing that shell the relaxed
    docs policy would *break* it — the policy names no script hash, and browsers
    intersect it with the shell's own meta policy, so its inline bootstrap
    script would be blocked.
    """
    if _is_api_path(path):
        return _DEFAULT_CSP
    if docs_enabled:
        return _DOCS_POLICIES.get(path, _SPA_CSP)
    return _SPA_CSP


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, *, docs_enabled: bool = True) -> None:
        super().__init__(app)
        self.docs_enabled = docs_enabled

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        path = request.url.path
        response = await call_next(request)
        for name, value in _BASE_HEADERS:
            response.headers[name] = value
        response.headers["Content-Security-Policy"] = _csp_for(
            path, docs_enabled=self.docs_enabled
        )
        # HTML documents must revalidate: the SPA shell names hashed asset
        # bundles that change every build, so a cached shell points at chunks
        # that may no longer exist. Set explicitly rather than inheriting
        # whatever FileResponse defaults to. Documents only — the hashed assets
        # they reference are immutable and cached for a year by nginx. API
        # responses are excluded; their routes own their own cache policy
        # (e.g. ``no-store`` on /health).
        is_html = response.headers.get("content-type", "").startswith("text/html")
        if is_html and not _is_api_path(path):
            response.headers.setdefault("Cache-Control", "no-cache")
        # Don't advertise the framework stack.
        if "server" in response.headers:
            del response.headers["server"]
        return response
