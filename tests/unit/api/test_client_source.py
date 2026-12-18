"""A per-source rate limit treats one IPv6 /64 as one sender.

A host is routinely handed a whole /64, so keying on the full IPv6 address
would let one machine rotate through 2^64 fresh buckets.
"""

from __future__ import annotations

import pytest
from starlette.requests import Request

from ghsci.api.auth_dependencies import client_address, client_source

pytestmark = pytest.mark.unit


def _request(host: str | None) -> Request:
    scope = {"type": "http", "client": None if host is None else (host, 50000)}
    return Request(scope)


@pytest.mark.parametrize(
    ("host", "source"),
    [
        ("203.0.113.7", "203.0.113.7"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("testclient", "testclient"),
        (None, "unknown"),
    ],
)
def test_client_source(host: str | None, source: str) -> None:
    assert client_source(_request(host)) == source


def test_client_address_keeps_the_full_address() -> None:
    assert client_address(_request("2001:db8:1:2:aaaa::1")) == "2001:db8:1:2:aaaa::1"
