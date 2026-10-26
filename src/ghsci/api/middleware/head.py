"""HEAD wherever GET is answered (RFC 9110 §9.3.2).

Starlette's ``Route`` adds HEAD to every GET route; FastAPI's ``APIRoute`` does
not, so a HEAD request matched no route but the ``/api`` catch-all and was told
the resource did not exist (404). Declaring ``methods=["GET", "HEAD"]`` on each
route would double every operation in the contract and leave the next new
route without it.

So this answers HEAD the way the RFC defines it: the request goes to the app as
a GET, and the response goes back with the GET's status and header fields and
no content. ``Content-Length`` stays the GET's, which is what a client asks HEAD
for. The cost is the GET's work, the same as a server that implements HEAD by
running GET; no route here registers a HEAD of its own.

Every response that carries ``Allow`` and lists GET gains HEAD (§10.2.1: the
methods the target supports), so a 405 tells the truth about HEAD too.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send


def _with_head(allow: bytes) -> bytes:
    methods = [method.strip() for method in allow.decode("latin-1").split(",")]
    if "GET" in methods and "HEAD" not in methods:
        methods.insert(methods.index("GET") + 1, "HEAD")
    return ", ".join(methods).encode("latin-1")


def _allow_head(message: Message) -> Message:
    if message["type"] != "http.response.start":
        return message
    headers = [
        (name, _with_head(value) if name.lower() == b"allow" else value)
        for name, value in message.get("headers", [])
    ]
    return {**message, "headers": headers}


class HeadMiddleware:
    """Answer HEAD as GET without the content; list HEAD beside GET in ``Allow``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        if scope["method"] != "HEAD":

            async def send_allowing_head(message: Message) -> None:
                await send(_allow_head(message))

            await self.app(scope, receive, send_allowing_head)
            return

        async def send_headers_only(message: Message) -> None:
            kind = message["type"]
            if kind == "http.response.start":
                await send(_allow_head(message))
            elif kind == "http.response.body":
                # The content is dropped piece by piece; the end of it is sent
                # once, empty, so the server closes the response as it would.
                if not message.get("more_body", False):
                    await send({"type": "http.response.body", "body": b""})
            elif kind == "http.response.pathsend":
                await send({"type": "http.response.body", "body": b""})
            else:
                await send(message)

        # A copy, not the server's own scope: the server reads ``method`` back
        # to know it must not frame a body.
        await self.app({**scope, "method": "GET"}, receive, send_headers_only)
