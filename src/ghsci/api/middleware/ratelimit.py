"""``RateLimit`` and ``RateLimit-Policy`` on the routes that charge a quota.

Per ``draft-ietf-httpapi-ratelimit-headers-11`` (2026-05), whose syntax has held
since -08: ``RateLimit-Policy`` lists each quota policy as a string item with its
quota ``q`` and window ``w`` in seconds, and ``RateLimit`` lists, per policy,
the quota ``r`` that remains and the seconds ``t`` that holds for. Both are
structured-field lists:

    RateLimit-Policy: "access-requests";q=5;w=3600
    RateLimit: "access-requests";r=4;t=3598

A route names the quotas a request is subject to with :func:`report_quota`
where it charges them; the middleware reads each one's state as the response
starts, so the fields count the request itself, a failed sign-in included, and
a refusal raised as a problem carries them like a success does.

Only the caller's own share is reported. A deployment-wide quota (``shared``)
appears only once it is spent: until then its count is everyone else's traffic,
which is nothing a caller can act on and something it should not see.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ghsci.auth.ratelimit import QuotaState

_STATE_KEY = "ratelimit_quotas"


class _Limiter(Protocol):
    def state(self, key: str, now: datetime) -> QuotaState: ...


class _Charged(_Limiter, Protocol):
    def record(self, key: str, now: datetime) -> None: ...


@dataclass(frozen=True)
class _Quota:
    policy: str
    limiter: _Limiter
    key: str
    shared: bool


def report_quota(
    request: Request, policy: str, limiter: _Limiter, key: str, *, shared: bool = False
) -> None:
    """Report ``limiter``'s quota for ``key`` on this response, as ``policy``.

    ``policy`` is the item name both fields carry: lower-case letters and
    hyphens. ``shared`` marks a deployment-wide quota, reported only when spent.
    """
    quotas: list[_Quota] = request.scope.setdefault("state", {}).setdefault(
        _STATE_KEY, []
    )
    quotas.append(_Quota(policy, limiter, key, shared))


def charge(
    request: Request,
    now: datetime,
    *,
    policy: str,
    limiter: _Charged,
    key: str,
    global_limiter: _Charged,
    global_key: str = "*",
) -> None:
    """Charge one request to ``key``'s quota and to the deployment-wide ceiling
    over it, reporting both (the ceiling as ``{policy}-all``, ``shared``).

    Both count every attempt: per key alone is weak against a flood from many
    keys, and the ceiling alone lets one caller spend the whole deployment's
    budget. Raises ``RateLimitedError`` past either; the caller maps it to its
    429 the way its routes do.
    """
    report_quota(request, policy, limiter, key)
    report_quota(request, f"{policy}-all", global_limiter, global_key, shared=True)
    limiter.record(key, now)
    global_limiter.record(global_key, now)


def _fields(quotas: list[_Quota], now: datetime) -> list[tuple[bytes, bytes]]:
    policies: list[str] = []
    limits: list[str] = []
    seen: set[str] = set()
    for quota in quotas:
        state = quota.limiter.state(quota.key, now)
        if quota.policy in seen or (quota.shared and state.remaining > 0):
            continue
        seen.add(quota.policy)
        name = f'"{quota.policy}"'
        policies.append(f"{name};q={state.quota};w={state.window_s}")
        limits.append(f"{name};r={state.remaining};t={state.reset_s}")
    if not policies:
        return []
    return [
        (b"ratelimit-policy", ", ".join(policies).encode("ascii")),
        (b"ratelimit", ", ".join(limits).encode("ascii")),
    ]


class RateLimitHeadersMiddleware:
    """Write the fields for every quota the request reported."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_fields(message: Message) -> None:
            if message["type"] == "http.response.start":
                quotas = scope.get("state", {}).get(_STATE_KEY)
                if quotas:
                    headers = list(message.get("headers", []))
                    headers += _fields(quotas, datetime.now(UTC))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_fields)
