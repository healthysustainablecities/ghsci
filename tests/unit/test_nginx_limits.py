"""Tier 1 — the request limits nginx applies, and the file that defines them.

``nginx -t`` in CI proves the pair loads; this proves what it says: every zone
``ghsci-app.conf`` names is defined in ``ghsci-limits.conf``, the sign-in routes
carry the slower limit and still reach the API, and refusals are 429.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_nginx_upload_limits import Block, _parse, _values

pytestmark = pytest.mark.unit

_NGINX = Path(__file__).resolve().parents[2] / "deploy" / "nginx"
_APP = _parse((_NGINX / "ghsci-app.conf").read_text())
_LIMITS = _parse((_NGINX / "ghsci-limits.conf").read_text())


def _zone(words: list[str]) -> str:
    (zone,) = [w for w in words if w.startswith("zone=")]
    return zone.removeprefix("zone=").split(":")[0]


def _location(block: Block, *head: str) -> Block:
    (found,) = [b for b in block.blocks if b.head == ["location", *head]]
    return found


def _walk(block: Block) -> list[Block]:
    return [block, *(b for child in block.blocks for b in _walk(child))]


def test_the_limits_file_defines_the_zones_by_client_address() -> None:
    assert not _LIMITS.blocks  # nothing but zones: it is included at http level
    requests = {_zone(v): v for v in _values(_LIMITS, "limit_req_zone")}
    connections = {_zone(v): v for v in _values(_LIMITS, "limit_conn_zone")}
    assert set(requests) == {"ghsci_api", "ghsci_auth"}
    assert set(connections) == {"ghsci_conn"}
    for words in (*requests.values(), *connections.values()):
        assert words[0] == "$binary_remote_addr"


def test_every_zone_the_app_config_names_is_defined() -> None:
    blocks = _walk(_APP)
    named_req = {_zone(v) for b in blocks for v in _values(b, "limit_req")}
    named_conn = {v[0] for b in blocks for v in _values(b, "limit_conn")}
    assert named_req == {_zone(v) for v in _values(_LIMITS, "limit_req_zone")}
    assert named_conn == {_zone(v) for v in _values(_LIMITS, "limit_conn_zone")}


def test_the_proxied_location_is_limited_and_the_assets_are_not() -> None:
    proxied = _location(_APP, "/")
    assert [_zone(v) for v in _values(proxied, "limit_req")] == ["ghsci_api"]
    assert [v[0] for v in _values(proxied, "limit_conn")] == ["ghsci_conn"]
    assets = _location(_APP, "^~", "/_app/immutable/")
    assert not _values(assets, "limit_req") and not _values(assets, "limit_conn")


def test_the_sign_in_routes_carry_both_limits_and_reach_the_api() -> None:
    proxied = _location(_APP, "/")
    auth = _location(proxied, "/api/v1/auth/")  # nested: inherits the proxy settings
    # A location that sets limit_req inherits none, so the general one is restated.
    assert _values(auth, "limit_req") == [
        *_values(proxied, "limit_req"),
        ["zone=ghsci_auth", "burst=20", "nodelay"],
    ]
    assert _values(auth, "proxy_pass") == _values(proxied, "proxy_pass")
    # One of these would stop every proxy_set_header above being inherited.
    assert not _values(auth, "proxy_set_header")


def test_a_refusal_is_a_429_and_nginx_does_not_name_its_version() -> None:
    assert _values(_APP, "limit_req_status") == [["429"]]
    assert _values(_APP, "limit_conn_status") == [["429"]]
    assert _values(_APP, "server_tokens") == [["off"]]


def test_the_stream_settings_are_kept() -> None:
    """Without them nginx falls back to 60 s and buffers the run's events."""
    proxied = _location(_APP, "/")
    assert _values(proxied, "proxy_buffering") == [["off"]]
    assert _values(proxied, "proxy_read_timeout") == [["3600s"]]
    assert _values(proxied, "proxy_send_timeout") == [["3600s"]]
    assert ["Connection", '""'] in _values(proxied, "proxy_set_header")
