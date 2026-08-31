"""Request-ID + W3C trace-context propagation.

Per ``docs/architecture/17_API_DESIGN.md``: every request carries a
``traceparent`` (parsed if the client supplied one, generated otherwise)
and a ``X-Request-ID`` (per-request UUID for human-friendly log
correlation). Both are echoed on every response, including errors, and
are reachable from handlers via ``request.state``.

The values populated here feed into the RFC 9457 problem+json
extension fields (``trace_id``, ``request_id``) and into OpenLineage
events emitted by the orchestrator (M6).
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Awaitable, Callable
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp

from ghsci.observability import log_context, trace_id_from_traceparent

# 00-<32 hex>-<16 hex>-<2 hex>. Per W3C Trace Context.
_TRACEPARENT_RE = re.compile(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")

# Accepted client-supplied X-Request-ID: bounded length, header-safe charset.
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")


def _new_traceparent() -> str:
    trace_id = secrets.token_hex(16)
    span_id = secrets.token_hex(8)
    return f"00-{trace_id}-{span_id}-01"


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Populate ``request.state.{request_id, traceparent, trace_id}``."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        client_traceparent = request.headers.get("traceparent", "")
        if _TRACEPARENT_RE.fullmatch(client_traceparent.lower()):
            traceparent = client_traceparent.lower()
        else:
            traceparent = _new_traceparent()

        # Only honor a client-supplied X-Request-ID when it matches a safe,
        # bounded charset — it is echoed into the response header and the RFC
        # 9457 problem body, so an unbounded/odd value is needless surface.
        # Otherwise mint a server-side UUID.
        client_request_id = request.headers.get("x-request-id", "")
        request_id = (
            client_request_id
            if _REQUEST_ID_RE.fullmatch(client_request_id)
            else str(uuid4())
        )

        trace_id = trace_id_from_traceparent(traceparent)
        # Never None here: traceparent was either regex-validated or minted.
        assert trace_id is not None
        request.state.request_id = request_id
        request.state.traceparent = traceparent
        request.state.trace_id = trace_id

        # Bind the IDs so every log record emitted while handling this request
        # carries them (the contextvar is copied into the downstream task).
        with log_context(request_id=request_id, trace_id=trace_id):
            response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        response.headers["traceparent"] = traceparent
        return response
