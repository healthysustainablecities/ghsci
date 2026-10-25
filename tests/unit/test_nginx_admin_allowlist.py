"""Tier 2 — the opt-in nginx allowlist for the administration API (plan SEC-1).

``deploy/nginx/ghsci-admin-allowlist.conf.example`` restricts the system and
admin APIs to listed addresses. It is OFF unless an operator copies it into
``ghsci-app.d/`` beside the installed ``ghsci-app.conf``: the beta's
administrators work remotely through nginx, so a restriction that shipped on
would lock them out of their own console.

CI's contract job runs ``nginx -t`` over both shapes (without and with the
snippet). That proves nginx accepts them; it cannot prove the snippet covers
the right routes, or that enabling it leaves the proxying intact. Those are the
claims pinned here, by reading the files: the route list comes from the
route-policy registry, which ``test_route_policy_coverage`` holds to the live
app, so a new administrative route outside the restricted prefixes fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._support.route_policy import ROUTE_POLICIES, RoutePolicy

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_APP_CONF = _ROOT / "deploy" / "nginx" / "ghsci-app.conf"
_SNIPPET = _ROOT / "deploy" / "nginx" / "ghsci-admin-allowlist.conf.example"
_SWITCH = _ROOT / "deploy" / "switch.sh"

_ADMIN_CLASSES = frozenset(
    {
        RoutePolicy.ADMIN,
        RoutePolicy.ADMIN_RECENT,
        RoutePolicy.SYSTEM_ADMIN,
        RoutePolicy.SYSTEM_ADMIN_RECENT,
    }
)

#: Under a restricted prefix but not administrative. The deploy drain polls it
#: on 127.0.0.1:8000 directly (``switch.sh``), never through nginx, so the
#: allowlist cannot blind the drain — pinned below rather than assumed.
_RESTRICTED_BUT_NOT_ADMIN = frozenset({("GET", "/api/v1/system/admission")})


def _directives(path: Path) -> str:
    """The file with comments removed. Neither file quotes a ``#``."""

    return "\n".join(line.split("#", 1)[0] for line in path.read_text().splitlines())


def _blocks(text: str, opener: str) -> dict[str, str]:
    """``{location argument: body}`` for each top-level ``opener`` block."""

    found: dict[str, str] = {}
    for match in re.finditer(rf"{opener}\s+(\S+)\s*\{{", text):
        depth, start = 1, match.end()
        for index in range(start, len(text)):
            depth += {"{": 1, "}": -1}.get(text[index], 0)
            if depth == 0:
                found[match.group(1)] = text[start:index]
                break
    return found


def _restricted_prefixes() -> dict[str, str]:
    return _blocks(_directives(_SNIPPET), r"location\s+\^~")


def _root_location() -> str:
    return _blocks(_directives(_APP_CONF), r"location")["/"]


def test_the_app_config_carries_the_hook_and_restricts_nothing() -> None:
    """Default-open by construction: the include matches no file until an
    operator puts one there, and nginx accepts a glob that matches nothing."""

    app_conf = _directives(_APP_CONF)
    assert re.search(r"include\s+ghsci-app\.d/\*\.conf\s*;", _root_location())
    for directive in ("allow", "deny", "auth_basic", "satisfy"):
        assert not re.search(rf"^\s*{directive}\s", app_conf, re.M), directive
    assert not (_ROOT / "deploy" / "nginx" / "ghsci-app.d").exists()


def test_every_administrative_route_is_behind_the_allowlist() -> None:
    prefixes = tuple(_restricted_prefixes())
    exposed = sorted(
        f"{method} {path}"
        for method, path, policy in ROUTE_POLICIES
        if policy in _ADMIN_CLASSES and not path.startswith(prefixes)
    )
    assert not exposed, (
        "administrative routes the allowlist snippet does not cover — add their "
        f"prefix to {_SNIPPET.name}: {exposed}"
    )


def test_the_allowlist_takes_nothing_a_member_needs() -> None:
    """A project owner deletes their own project; that is not administration,
    and an allowlist that blocked it would break every remote member."""

    prefixes = tuple(_restricted_prefixes())
    caught = {
        (method, path)
        for method, path, policy in ROUTE_POLICIES
        if path.startswith(prefixes) and policy not in _ADMIN_CLASSES
    }
    assert caught == _RESTRICTED_BUT_NOT_ADMIN
    assert 'API="${GHSCI_API_URL:-http://127.0.0.1:8000}"' in _SWITCH.read_text()


def test_each_restricted_location_denies_by_default_and_still_proxies() -> None:
    upstream = re.search(r"proxy_pass\s+(\S+)\s*;", _root_location())
    assert upstream is not None
    for prefix, body in _restricted_prefixes().items():
        rules = re.findall(r"^\s*(allow|deny)\s+(\S+)\s*;", body, re.M)
        assert rules, prefix
        assert rules[-1] == ("deny", "all"), f"{prefix} must end in `deny all;`"
        # proxy_pass is not inherited by a nested location; everything else is.
        assert re.search(rf"proxy_pass\s+{re.escape(upstream.group(1))}\s*;", body)
        # One proxy_set_header here would silently drop EVERY one inherited
        # from `location /` — X-Forwarded-For among them, which the API's
        # rate limits and its local-callers check read.
        assert "proxy_set_header" not in body, prefix
