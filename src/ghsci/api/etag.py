"""Shared ETag/304 helpers for cacheable reads.

Per ``17_API_DESIGN.md``: a deterministic ``sha256`` ETag over the canonical
(sorted-key) JSON body, a ``Cache-Control`` the caller chooses, and a 304 when
``If-None-Match`` names it. Factored out so the catalog surface and the config
schema (and future read-only endpoints) share one implementation, and so every
route that sends an ETag reads ``If-None-Match`` the one way RFC 9110 defines
(:func:`etag_matches`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from fastapi import Request, Response, status

from ghsci._hashing import canonical_blob

# One member of the list: optional whitespace, an entity-tag or nothing (the
# #rule allows empty members), then a comma or the end. ``etagc`` is %x21,
# %x23-7E and obs-text, so a comma inside the quotes belongs to the tag.
_MEMBER = re.compile(
    r'[ \t]*(?:(?:W/)?(?P<tag>"[\x21\x23-\x7e\x80-\xff]*")[ \t]*)?(?:,|\Z)'
)

# The Cache-Control policies of the cacheable reads (17_API_DESIGN.md, "HTTP
# caching"). Named once so an endpoint class changes its policy in one place.

#: Project-scoped reads that any apply can change: revalidate every time, while
#: the ETag still lets a 304 skip the body.
PRIVATE_REVALIDATE = "private, max-age=0, must-revalidate"
#: A project file named by its inputs, whose bytes never change.
PRIVATE_IMMUTABLE = "private, max-age=31536000, immutable"
#: Public reads that change only with an app release (catalog, config schema):
#: a short shared cache, then the ETag.
PUBLIC_SHORT = "public, max-age=300, must-revalidate"

#: What a route answered by :func:`etagged_json` adds to its ``responses``.
NOT_MODIFIED: dict[int | str, dict[str, Any]] = {
    304: {"description": "Unchanged since the client's ETag"}
}

#: What a 304 repeats from the 200 it stands for (RFC 9110 §15.4.5).
_VALIDATORS = frozenset(
    {
        "cache-control",
        "content-location",
        "etag",
        "expires",
        "last-modified",
        "vary",
    }
)


def _opaque(tag: str) -> str:
    return tag[2:] if tag.startswith("W/") else tag


def tag_value(tag: str) -> str | None:
    """What an ``If-Match`` of one entity tag names, whether or not a compressing
    proxy weakened it; ``None`` for ``*``, which names whatever is stored."""
    return None if tag.strip() == "*" else _opaque(tag.strip()).strip('"')


def etag_matches(field: str | None, etag: str) -> bool:
    """Whether an ``If-None-Match`` value names ``etag`` (RFC 9110 §13.1.2).

    The field is ``*`` or a list of entity tags, and the comparison is weak:
    ``W/"x"`` and ``"x"`` match each other, which is what lets a client
    revalidate with the tag a compressing proxy weakened. A field that is not
    a list of entity tags matches nothing, so the client gets the full answer.
    """
    if field is None:
        return False
    if field.strip() == "*":
        return True
    tags: set[str] = set()
    position = 0
    while position < len(field):
        member = _MEMBER.match(field, position)
        if member is None:
            return False
        if member["tag"] is not None:
            tags.add(member["tag"])
        position = member.end()
    return _opaque(etag) in tags


def not_modified(request: Request, headers: Mapping[str, str]) -> Response | None:
    """The 304 for a GET whose ``If-None-Match`` names the ETag in ``headers``,
    carrying the validators those headers hold; ``None`` when it does not.

    For a response built before its ETag is checked: a file, whose tag comes
    from its size and modification time."""
    etag = headers.get("etag")
    if etag is None or not etag_matches(request.headers.get("if-none-match"), etag):
        return None
    kept = {name: value for name, value in headers.items() if name in _VALIDATORS}
    return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=kept)


def etagged_json(
    payload: Any,
    request: Request,
    *,
    cache_control: str,
    language: str | None = None,
) -> Response:
    """Serialize ``payload`` to canonical JSON with an ETag + ``Cache-Control``;
    return 304 (no body) when the client's ``If-None-Match`` already names it.

    ``language`` marks a body served in the request's language
    (``ghsci.api.vocabulary``): it is named in ``Content-Language``, a cache keys
    on ``Accept-Language``, and the ETag differs per language even where a
    language has nothing translated yet."""
    body = canonical_blob(payload)
    digest = hashlib.sha256(body)
    headers = {"Cache-Control": cache_control}
    if language is not None:
        digest.update(language.encode())
        headers |= {"Content-Language": language, "Vary": "Accept-Language"}
    etag = '"' + digest.hexdigest()[:32] + '"'
    headers["ETag"] = etag
    if etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
