"""What a browser NAVIGATION looks like on the wire.

FastAPI's SPA fallback (``app.frontend(..., fallback="index.html")``) serves the
shell for an unmatched path only when the request's ``Accept`` admits HTML —
``_is_frontend_navigation_request`` in ``fastapi.routing``. That gate arrived in
FastAPI 0.141; before it, a bare ``*/*`` — the default for ``curl``, ``requests``
and ``TestClient`` — also got the shell.

The gate is the behaviour we want, and it is the same hazard the ``/api``
catch-all in ``create_app`` was written to close: an API client that mistypes a
path must get a problem document, not an HTML 200. Tests that assert a DOCUMENT
is served therefore have to ask for one the way a browser does; tests that assert
an API response must not.
"""

from __future__ import annotations

from typing import Final

#: Chrome's document-navigation `Accept`, verbatim. A literal rather than a
#: hand-simplified `text/html` so the header we pin is one a real browser sends.
NAVIGATION_HEADERS: Final[dict[str, str]] = {
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8"
    )
}
