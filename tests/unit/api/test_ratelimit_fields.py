"""Tier 2 — rate-limited routes say where the caller stands.

Per ``draft-ietf-httpapi-ratelimit-headers-11``: ``RateLimit-Policy`` names each
quota a response is subject to (``q`` requests per ``w`` seconds) and
``RateLimit`` what is left of it (``r``) and for how long that holds (``t``).
The design promised them from v1 and nothing sent them: a client learned of a
limit only from the 429 that refused it.

Only the caller's own share is reported. A deployment-wide quota stays out of
the fields until it is spent, because its count is everyone else's traffic.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from ghsci.api.docs_app import build_documentation_app
from ghsci.auth.ratelimit import RequestRateLimiter

pytestmark = pytest.mark.unit

_RATE_LIMITED = {
    "login",
    "totp_verify",
    "probe_invite",
    "accept_invite",
    "oauth_start",
    "oauth_callback",
    "request_access",
    "create_invite",
    "resend_invite",
    "convert_access_request",
    "gtfs_feed_check",
    "gtfs_feed_datasets",
    "gtfs_days",
    "start_gtfs_download",
    "export_my_data",
}

_ITEM = r'"(?P<name>[a-z-]+)"'


@pytest.fixture(scope="module")
def spec(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return build_documentation_app(tmp_path_factory.mktemp("rl")).openapi()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(build_documentation_app(tmp_path)) as client:
        yield client


def _fields(
    response: Any,
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """``(policies, limits)``: each header's items as ``{name: {param: value}}``."""

    def parse(value: str) -> dict[str, dict[str, int]]:
        items: dict[str, dict[str, int]] = {}
        for item in value.split(","):
            name, *params = item.strip().split(";")
            match = re.fullmatch(_ITEM, name)
            assert match, f"not a string item: {item!r}"
            items[match["name"]] = {
                key: int(raw) for key, raw in (p.split("=", 1) for p in params)
            }
        return items

    return parse(response.headers["ratelimit-policy"]), parse(
        response.headers["ratelimit"]
    )


def test_rate_limited_operations_document_the_fields(spec: dict[str, Any]) -> None:
    for path, methods in spec["paths"].items():
        for operation in methods.values():
            if operation["operationId"] not in _RATE_LIMITED:
                continue
            success = next(
                response
                for status, response in operation["responses"].items()
                if status.startswith(("2", "3"))
            )
            assert {"RateLimit", "RateLimit-Policy"} <= set(success["headers"]), path
            assert "429" in operation["responses"], path
    too_many = spec["components"]["responses"]["TooManyRequests"]["headers"]
    assert {"RateLimit", "RateLimit-Policy", "Retry-After"} <= set(too_many)


def test_an_access_request_reports_the_callers_quota(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/access-requests", json={"email": "ada@example.org"}
    )

    assert response.status_code == 202
    policies, limits = _fields(response)
    assert policies == {"access-requests": {"q": 5, "w": 3600}}
    assert limits["access-requests"]["r"] == 4
    assert 0 < limits["access-requests"]["t"] <= 3600


def test_the_refusal_says_the_quota_is_spent(client: TestClient) -> None:
    for n in range(5):
        client.post("/api/v1/auth/access-requests", json={"email": f"{n}@example.org"})

    refused = client.post(
        "/api/v1/auth/access-requests", json={"email": "late@example.org"}
    )

    assert refused.status_code == 429
    _, limits = _fields(refused)
    assert limits["access-requests"]["r"] == 0
    # Retry-After never points earlier than the window the fields describe.
    assert int(refused.headers["retry-after"]) >= limits["access-requests"]["t"]


def test_a_deployment_wide_quota_appears_only_once_spent(
    client: TestClient,
) -> None:
    state = client.app.state  # type: ignore[attr-defined]
    state.auth_runtime = replace(
        state.auth_runtime,
        limiter_access_requests_global=RequestRateLimiter(
            max_requests=2, window_s=3600, max_keys=1
        ),
    )

    first, last, refused = (
        client.post("/api/v1/auth/access-requests", json={"email": f"{n}@example.org"})
        for n in range(3)
    )

    assert "access-requests-all" not in _fields(first)[0]
    assert last.status_code == 202
    assert _fields(last)[1]["access-requests-all"]["r"] == 0
    assert refused.status_code == 429
    policies, limits = _fields(refused)
    assert policies["access-requests-all"] == {"q": 2, "w": 3600}
    assert limits["access-requests-all"]["r"] == 0
    # The caller's own share is still there: it was not this caller's quota.
    assert limits["access-requests"]["r"] == 2


def test_a_failed_sign_in_spends_the_sign_in_quota(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.org", "password": "not-the-password-1"},
    )

    assert response.status_code == 401
    policies, limits = _fields(response)
    assert policies == {"sign-in": {"q": 50, "w": 900}}
    # Counted after the attempt failed, not before.
    assert limits["sign-in"]["r"] == 49


def test_routes_without_a_quota_send_no_fields(client: TestClient) -> None:
    response = client.get("/api/v1/health")
    assert "ratelimit" not in response.headers
    assert "ratelimit-policy" not in response.headers


def test_one_ipv6_64_shares_one_access_request_quota(tmp_path: Path) -> None:
    app = build_documentation_app(tmp_path)

    def remaining(host: str) -> int:
        with TestClient(app, client=(host, 50000)) as peer:
            response = peer.post(
                "/api/v1/auth/access-requests", json={"email": "ada@example.org"}
            )
        return _fields(response)[1]["access-requests"]["r"]

    assert remaining("2001:db8:1:2::1") == 4
    # Another address in the same /64 is the same sender.
    assert remaining("2001:db8:1:2:ffff::9") == 3
    # The next /64 is not.
    assert remaining("2001:db8:1:3::1") == 4
