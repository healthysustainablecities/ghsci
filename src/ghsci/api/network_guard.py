"""With sign-in off, answer only this machine (plan SEC-1).

``auth.mode=disabled`` is the legacy shared workspace: no session, no owner,
and an admin gate that passes every caller (``require_admin_gate``). That is a
reasonable contract for one person on a laptop and a dangerous one on a LAN,
where it hands ``POST /api/v1/system/reset`` to anyone who can reach the port.
This guard keeps the contract and narrows its audience: a request whose client
address is not loopback gets 403 ``unauthenticated_network_access_refused``,
unless the operator opted in with ``auth.allow_unauthenticated_network_access``.

Why per request and not at startup: uvicorn binds its socket AFTER the
application's lifespan has started and never tells the application where it
listens (``server.host`` was retired as inert for exactly that reason). The
request's client address is the one fact that is both available and true,
whatever launched the process.

Why the client and not the local socket address: a reverse proxy on the same
host connects from 127.0.0.1, so the socket would call every request local.
uvicorn rewrites ``scope["client"]`` from ``X-Forwarded-For`` only when the
immediate peer is a trusted proxy (``--forwarded-allow-ips``, default loopback),
and takes the rightmost untrusted entry — so a remote caller cannot claim to be
local, and nginx's overwritten header (``ghsci-app.conf``) names the real one.
The one way to defeat that is ``--forwarded-allow-ips='*'`` on a TCP listener,
which lets any caller name itself 127.0.0.1 — here and in the login rate
limits alike.

Only addresses are judged. A TCP peer always has one; what has none is an
in-process client such as Starlette's ``testclient``, and a Unix socket, whose
peer has no address and whose proxy's header uvicorn applies only when told to
trust it. A socket is reachable only through the filesystem, which makes it a
choice somebody made, not an accident of ``--host``.

Pure ASGI, like ``origin_guard.py``: only a refusal builds a problem response.
"""

from __future__ import annotations

import ipaddress
import logging

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

_log = logging.getLogger("ghsci.api.network_guard")

_OPT_IN = "GHSCI_AUTH__ALLOW_UNAUTHENTICATED_NETWORK_ACCESS"

#: Read by the person at the other machine, who is most often the operator's
#: colleague or the operator in Docker — so it names both ways out, and the
#: one setting to type, rather than a code to look up.
_REJECTION_DETAIL = (
    "Authentication is disabled (GHSCI_AUTH__MODE=disabled), so anyone "
    "who reaches this server could change or delete every project. It "
    "therefore answers only requests made on the machine it runs on. To "
    "use it from elsewhere, turn on accounts (docs/DEPLOY.md, 'Multi-user "
    "cutover'), or, if everyone who can reach it may do all of that, set "
    f"{_OPT_IN}=true and restart. In Docker every request arrives from "
    "Docker's network: publish the port on 127.0.0.1 only and set that "
    "variable, as compose.yaml does."
)


def is_remote_client(host: str | None) -> bool:
    """True only for a client ADDRESS that is not loopback.

    IPv4-mapped IPv6 (``::ffff:127.0.0.1``, what a dual-stack socket reports
    for an IPv4 peer) is judged by the IPv4 inside: Python 3.12's
    ``is_loopback`` does not look there.
    """

    if host is None:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return not address.is_loopback


class LocalCallersOnlyMiddleware:
    """ASGI wrapper refusing non-loopback clients with 403."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app
        self._reported = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # HTTP only, like the origin guard: the application has no websocket
        # route, and lifespan has no client.
        if scope["type"] == "http":
            client = scope.get("client")
            host = client[0] if client else None
            if is_remote_client(host):
                self._report(host)
                from ghsci.api.errors import _problem

                response = _problem(
                    Request(scope),
                    status=403,
                    code="unauthenticated_network_access_refused",
                    title="Sign-in is off, so this server answers only its own machine",
                    detail=_REJECTION_DETAIL,
                )
                await response(scope, receive, send)
                return
        await self._app(scope, receive, send)

    def _report(self, host: str | None) -> None:
        # Once per process. uvicorn's access log already records every 403
        # with its address; what the operator needs from us is the reason and
        # the way out, and a LAN scan must not turn that into a log flood.
        if self._reported:
            return
        self._reported = True
        _log.warning(
            "refused a request from %s: authentication is disabled, so this "
            "server answers only its own machine. Turn on accounts, or set "
            "%s=true if everyone who can reach it may change and delete every "
            "project.",
            host,
            _OPT_IN,
            extra={"event": "unauthenticated_network_access_refused"},
        )
