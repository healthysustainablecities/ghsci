"""Shared ETag/304 helper for cacheable read-only JSON endpoints.

Per ``17_API_DESIGN.md``: a deterministic ``sha256`` ETag over the canonical
(sorted-key) JSON body, a ``Cache-Control`` the caller chooses, and a 304 on a
matching ``If-None-Match``. Factored out so the catalog surface and the config
schema (and future read-only endpoints) share one implementation.
"""

from __future__ import annotations

import hashlib
from typing import Any

from fastapi import Request, Response, status

from ghsci._hashing import canonical_blob


def etagged_json(
    payload: Any,
    request: Request,
    *,
    cache_control: str,
    language: str | None = None,
) -> Response:
    """Serialize ``payload`` to canonical JSON with an ETag + ``Cache-Control``;
    return 304 (no body) when the client's ``If-None-Match`` already matches.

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
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
