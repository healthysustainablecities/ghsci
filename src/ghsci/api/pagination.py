"""Cursor-based pagination per ``docs/architecture/17_API_DESIGN.md``.

One dialect for every paged list: the request takes ``limit`` (capped) and
``page_token``; the response carries ``next_page_token`` and, when there is a
next page, an RFC 8288 ``Link: <…>; rel="next"`` naming it. The contract
documents each paged operation's ``Link`` header and its OpenAPI ``next`` link
from its ``page_token`` parameter (``ghsci.api.openapi``), so a list cannot be
paged one way and documented another.

Tokens are opaque to clients but are deterministic: a base64url-encoded
JSON dict prefixed with a version byte (``v1.``). The version byte
exists so we can rotate the encoding scheme later without silently
breaking active cursors — old-format tokens return ``400`` with
``code=cursor_version_unsupported`` so clients reset to the first page.

Kept hand-rolled: it's ~50 LOC of stdlib ``base64`` + the shared
``ghsci._hashing.canonical_blob`` over a small dict, stable and well-tested.
If a maintained pagination library (e.g. ``fastapi-pagination``) is adopted
project-wide, this module is redundant and can be retired.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from ghsci._hashing import canonical_blob

CURSOR_VERSION = "v1"

#: The largest page a list of records answers, and the page it answers when the
#: request names none. A list whose entries are numbers rather than records
#: sets its own (the indicator values).
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50

PageToken = Annotated[
    str | None,
    Query(
        description="The `next_page_token` of the previous page. Leave it out "
        "for the first page."
    ),
]
PageSize = Annotated[
    int,
    Query(ge=1, le=MAX_PAGE_SIZE, description="The most entries this page holds."),
]


class InvalidCursorError(ValueError):
    """A ``page_token`` that does not decode."""


class UnsupportedCursorVersionError(ValueError):
    """A ``page_token`` issued under another cursor version."""


def encode_cursor(payload: dict[str, Any]) -> str:
    raw = canonical_blob(payload)
    body = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    return f"{CURSOR_VERSION}.{body}"


def decode_cursor(token: str) -> dict[str, Any]:
    try:
        version, body = token.split(".", 1)
    except ValueError as exc:
        raise InvalidCursorError("malformed cursor token") from exc
    if version != CURSOR_VERSION:
        raise UnsupportedCursorVersionError(version)
    padding = "=" * (-len(body) % 4)
    try:
        raw = base64.urlsafe_b64decode(body + padding)
    except (binascii.Error, ValueError) as exc:
        raise InvalidCursorError("cursor payload not base64url") from exc
    try:
        decoded = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise InvalidCursorError("cursor payload not JSON") from exc
    if not isinstance(decoded, dict):
        raise InvalidCursorError("cursor payload must be a JSON object")
    return decoded


#: Query parameters a next link never repeats: the token it replaces, and the
#: administration lists' old name for it.
_TOKEN_PARAMETERS = ["page_token", "cursor"]


def link_next(
    request: Request, response: Response, next_page_token: str | None
) -> None:
    """Name the next page in ``Link`` (RFC 8288), when there is one.

    The target is this request's own path and query with ``page_token``
    replaced, so the limit and the filters carry over. A path-absolute
    reference rather than an absolute URL: the scheme and host a proxy
    presents are not the ones this process sees, and a relative target
    resolves against whatever the client asked.
    """
    if next_page_token is None:
        return
    target = request.url.remove_query_params(_TOKEN_PARAMETERS).include_query_params(
        page_token=next_page_token
    )
    response.headers["Link"] = f'<{target.path}?{target.query}>; rel="next"'


def keyset_page[Row](
    rows: list[Row], limit: int, token_of: Callable[[Row], str]
) -> tuple[list[Row], str | None]:
    """One page from rows read in keyset order (``limit + 1`` of them, or more):
    the page, and ``token_of`` its last row when a row beyond it says there is
    more."""
    page = rows[:limit]
    if len(rows) <= limit or not page:
        return page, None
    return page, token_of(page[-1])


class PageEnvelope[T](BaseModel):
    """Standard list-endpoint response shape (PEP 695 generic)."""

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_page_token: str | None = None
    total_estimate: int | None = Field(
        default=None,
        description=(
            "Optional; backends that cannot compute cheaply omit. The "
            "frontend treats it as a hint, not a contract."
        ),
    )
