"""What a browser NAVIGATION looks like on the wire.

FastAPI's SPA fallback serves the shell for an unmatched path only when the
request's ``Accept`` admits HTML (``_is_frontend_navigation_request`` in
``fastapi.routing``, from 0.141). That gate is the behaviour we want: it is the
same hazard the ``/api`` catch-all in ``create_app`` closes — an API client that
mistypes a path must get a problem document, not an HTML 200. So a test that
asserts a DOCUMENT is served has to ask for one; a test that asserts an API
response must not. `deploy/release.sh` and `deploy/switch.sh` carry the same
header for the same reason.
"""

from __future__ import annotations

from typing import Final

#: Only ``text/html`` reaches the predicate; the `*/*` tail is what a browser
#: actually sends after it.
NAVIGATION_HEADERS: Final[dict[str, str]] = {"Accept": "text/html,*/*;q=0.8"}
