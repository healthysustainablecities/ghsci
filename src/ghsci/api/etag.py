"""Shared ETag/304 helper for cacheable read-only JSON endpoints.

Per ``17_API_DESIGN.md``: a deterministic ``sha256`` ETag over the canonical
(sorted-key) JSON body, a ``Cache-Control`` the caller chooses, and a 304 on a
matching ``If-None-Match``. Factored out so the catalog surface and the config
schema (and future read-only endpoints) share one implementation.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import Request, Response, status


def etagged_json(payload: Any, request: Request, *, cache_control: str) -> Response:
    """Serialize ``payload`` to canonical JSON with an ETag + ``Cache-Control``;
    return 304 (no body) when the client's ``If-None-Match`` already matches."""
    body = json.dumps(payload, default=str, sort_keys=True).encode("utf-8")
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": cache_control}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
