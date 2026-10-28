"""Request body-size guard.

``DeploymentConfig.server.body_size_limit_mb`` declared a limit but nothing
enforced it, so a client could stream an arbitrarily large body and OOM the
process — the config-validate endpoint (which ``await request.body()``s) is the
most exposed surface.

This is a pure-ASGI middleware that enforces the limit against the ACTUAL bytes
on the receive stream, not just the ``Content-Length`` header: a client can omit
the header (chunked transfer), send an invalid one, or declare a smaller length
than it streams. It counts bytes across ``http.request`` messages and rejects
with an RFC 9457 ``413`` as soon as the cumulative body exceeds the limit —
before the route runs, so the rejection can't be swallowed by the app's
exception handlers. ``Content-Length`` is used only as an early-out so an
honestly-declared oversize body is rejected without buffering.
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ghsci.api.errors import _problem


async def _disconnected_receive() -> Message:
    """A ``receive`` that always reports the client as gone. Used both for the
    413 response (which never reads the body) and when the upstream stream
    disconnects mid-read."""
    return {"type": "http.disconnect"}


def _replay_receive(body: bytes, receive: Receive) -> Receive:
    """Return a ``receive`` that yields the buffered body once, then hands every
    further read to the server's own ``receive``, which waits for the client to
    go. Answering ``http.disconnect`` at once instead tells a response that
    watches for one (Starlette's FileResponse and StreamingResponse on an ASGI
    spec below 2.4, which uvicorn reports) that the client left, and it stops
    sending the body."""
    sent = False

    async def replay() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return replay


def _declared_content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", ()):
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


class BodySizeLimitMiddleware:
    """Reject requests whose body exceeds ``max_body_bytes`` (measured on the
    receive stream, independent of the declared ``Content-Length``)."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        max_body_bytes: int,
        streaming_paths: tuple[str, ...] = (),
    ) -> None:
        self.app = app
        self._max_body_bytes = max_body_bytes
        # POST paths exempt from the buffer-and-count guard. The file-upload route
        # streams to disk under its own per-profile size cap, so buffering its
        # (potentially large) body in memory here would defeat the purpose.
        self._streaming_paths = frozenset(streaming_paths)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope["method"] == "POST" and scope["path"] in self._streaming_paths:
            await self.app(scope, receive, send)
            return

        # Early-out: an honestly-declared oversize body is rejected without
        # buffering. A missing/invalid/understated header falls through to the
        # byte-counting read below, so this is an optimization, not the guard.
        declared = _declared_content_length(scope)
        if declared is not None and declared > self._max_body_bytes:
            await self._reject(scope, send, observed=declared)
            return

        # Buffer-and-count the body up to the limit, then replay it to the app.
        # Rejecting here (before invoking the app) keeps the 413 out of the
        # inner exception handlers' reach.
        chunks: list[bytes] = []
        total = 0
        more_body = True
        while more_body:
            message = await receive()
            if message["type"] == "http.disconnect":
                # Client gone: let the app observe the disconnect.
                await self.app(scope, _disconnected_receive, send)
                return
            if message["type"] != "http.request":
                break
            chunk = message.get("body", b"")
            total += len(chunk)
            if total > self._max_body_bytes:
                await self._reject(scope, send, observed=total)
                return
            chunks.append(chunk)
            more_body = bool(message.get("more_body", False))

        await self.app(scope, _replay_receive(b"".join(chunks), receive), send)

    async def _reject(self, scope: Scope, send: Send, *, observed: int) -> None:
        response = _problem(
            Request(scope),
            status=413,
            code="payload_too_large",
            title="Payload Too Large",
            detail=(
                f"Request body of at least {observed} bytes exceeds the "
                f"{self._max_body_bytes}-byte limit."
            ),
            context={"max_body_bytes": self._max_body_bytes},
        )
        await response(scope, _disconnected_receive, send)
