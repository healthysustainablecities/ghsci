"""Planetary Computer: its STAC API, and the anonymous token its files need."""

from __future__ import annotations

import threading
import time

import httpx

from ghsci.imagery.read import READ_RETRY
from ghsci.retrying import retry_transient

STAC_URL = "https://planetarycomputer.microsoft.com/api/stac/v1"
_SAS_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token"
#: Tokens last about an hour; a scene's reads must not outlive one.
_TOKEN_LIFE_S = 40 * 60

_tokens: dict[tuple[str, str], tuple[str, float]] = {}
_lock = threading.Lock()


def _fetch_token(account: str, container: str) -> str:
    response = httpx.get(f"{_SAS_URL}/{account}/{container}", timeout=60)
    response.raise_for_status()
    return str(response.json()["token"])


def signed(href: str) -> str:
    """``href`` with a token for its storage account and container: a token asked for
    by collection is refused (403) on some accounts. Asked for one at a time, since
    parallel first requests are rate-limited."""
    account, container = href.split("/")[2].split(".")[0], href.split("/")[3]
    with _lock:
        token, expires = _tokens.get((account, container), ("", 0.0))
        if expires <= time.monotonic():
            token = retry_transient(
                lambda: _fetch_token(account, container),
                policy=READ_RETRY,
                retry_on=httpx.HTTPError,
            )
            _tokens[account, container] = (token, time.monotonic() + _TOKEN_LIFE_S)
    return f"{href}?{token}"
