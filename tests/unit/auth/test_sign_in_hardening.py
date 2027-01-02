"""The ``next`` address after sign-in, and the names of the two helper cookies."""

from __future__ import annotations

import pytest

from ghsci.api.routes.auth import _validated_next
from ghsci.auth.cookies import (
    clear_invite_flow_cookie,
    clear_oauth_binding_cookie,
    invite_flow_cookie,
    invite_flow_cookie_name,
    oauth_binding_cookie,
    oauth_binding_cookie_name,
)
from ghsci.settings.deployment import AuthSettings


@pytest.mark.parametrize(
    "raw", ["/\\evil.com", "/\\/evil.com", "/\tfoo", "/a\r\nb", "/\x00", "//evil.com"]
)
def test_next_with_a_backslash_or_control_character_is_refused(raw: str) -> None:
    """A browser reads ``\\`` as ``/`` and drops tabs and line breaks, so these
    leave the site like ``//evil.com``."""
    assert _validated_next(raw) is None


def test_an_ordinary_next_is_kept() -> None:
    assert _validated_next("/projects/1?tab=a b") == "/projects/1?tab=a b"


def test_secure_helper_cookies_take_the_host_prefix() -> None:
    settings = AuthSettings(cookie_secure=True)

    assert invite_flow_cookie_name(settings) == "__Host-ghsci_invite_flow"
    assert oauth_binding_cookie_name(settings) == "__Host-ghsci_oauth_binding"
    for spec in (
        invite_flow_cookie(settings, "v"),
        clear_invite_flow_cookie(settings),
        oauth_binding_cookie(settings, "v"),
        clear_oauth_binding_cookie(settings),
    ):
        # What the prefix demands of the cookie; CookieSpec has no Domain at all.
        assert spec.key.startswith("__Host-ghsci_")
        assert spec.secure and spec.path == "/"


def test_helper_cookies_keep_their_plain_names_without_secure() -> None:
    settings = AuthSettings(cookie_secure=False)

    assert invite_flow_cookie(settings, "v").key == "ghsci_invite_flow"
    assert oauth_binding_cookie(settings, "v").key == "ghsci_oauth_binding"
