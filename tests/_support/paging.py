"""Walk a paged list the way a client that reads only headers would.

``17_API_DESIGN.md`` makes the RFC 8288 ``Link`` header as authoritative as the
body's ``next_page_token``, so these follow the header and check it against the
body on every page.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

_NEXT = re.compile(r'<(?P<target>[^>]*)>\s*;\s*rel="next"')


def next_link(response: Any) -> str | None:
    """The ``rel="next"`` target of a response's ``Link`` header, if any."""
    match = _NEXT.search(response.headers.get("link", ""))
    return None if match is None else match["target"]


def walk_pages(
    client: TestClient,
    url: str,
    params: dict[str, Any] | None = None,
    *,
    items: str = "items",
    max_pages: int = 50,
) -> list[list[Any]]:
    """Every page, first to last, following ``Link: <…>; rel="next"``.

    Bounded so a paging bug fails instead of hanging. ``items`` names the body
    member that holds a page's entries.
    """
    pages: list[list[Any]] = []
    response = client.get(url, params=params)
    for _ in range(max_pages):
        assert response.status_code == 200, response.text
        body = response.json()
        pages.append(body[items])
        target = next_link(response)
        token = body["next_page_token"]
        if target is None:
            assert token is None, "the body names a next page the header does not"
            return pages
        assert parse_qs(urlsplit(target).query)["page_token"] == [token]
        response = client.get(target)
    raise AssertionError(f"paging did not end within {max_pages} pages")
