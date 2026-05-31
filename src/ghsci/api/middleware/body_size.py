"""Request body-size guard.

``DeploymentConfig.server.body_size_limit_mb`` declared a limit but nothing
enforced it, so a client could stream an arbitrarily large body and OOM the
process — the config-validate endpoint (which ``await request.body()``s) is the
most exposed surface. This middleware rejects oversized requests up front with
an RFC 9457 ``413`` based on the ``Content-Length`` header.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from ghsci.api.errors import _problem


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject requests whose declared ``Content-Length`` exceeds the limit."""

    def __init__(self, app: ASGIApp, *, max_body_bytes: int) -> None:
        super().__init__(app)
        self._max_body_bytes = max_body_bytes

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                declared = None
            if declared is not None and declared > self._max_body_bytes:
                return _problem(
                    request,
                    status=413,
                    code="payload_too_large",
                    title="Payload Too Large",
                    detail=(
                        f"Request body of {declared} bytes exceeds the "
                        f"{self._max_body_bytes}-byte limit."
                    ),
                    context={"max_body_bytes": self._max_body_bytes},
                )
        return await call_next(request)
