"""File downloads: one way to name the file a response is saved (or shown) as.

Every route that hands the user a file it built in memory (a CSV, a GeoJSON
collection, a card, a snapshot) answers through :func:`file_response`, so the
``Content-Disposition`` header is built in one place. Immutable files served
from disk go through :func:`immutable_file` (Starlette's ``FileResponse``, which
builds the header itself).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import Request, Response
from starlette.responses import FileResponse

from ghsci.api.etag import PRIVATE_IMMUTABLE, not_modified


def content_disposition(filename: str, disposition: str = "attachment") -> str:
    """The header that names a download. Filenames use the same RFC 5987 encoding as
    Starlette's disk downloads, including Unicode and header metacharacters."""
    encoded = quote(filename)
    if encoded != filename:
        return f"{disposition}; filename*=utf-8''{encoded}"
    return f'{disposition}; filename="{filename}"'


def file_response(
    content: bytes | str,
    *,
    media_type: str,
    filename: str,
    disposition: Literal["attachment", "inline"] = "attachment",
    headers: dict[str, str] | None = None,
) -> Response:
    """``content`` as a file named ``filename``: saved (``attachment``) or shown
    in the browser (``inline``)."""
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition(filename, disposition),
            **(headers or {}),
        },
    )


def geojson_file(collection: dict[str, Any], filename: str) -> Response:
    """A GeoJSON ``FeatureCollection`` (foreign members included) as a download."""
    return file_response(
        json.dumps(collection), media_type="application/geo+json", filename=filename
    )


def immutable_file(
    request: Request, path: Path, media_type: str, **kwargs: Any
) -> Response:
    """The file at ``path``, cached for a year, with Range support — or the 304
    its ETag earns. ``kwargs`` (``filename``, ``content_disposition_type``) go to
    ``FileResponse``."""
    response = FileResponse(
        path,
        # Stat now, so the ETag exists before If-None-Match is read.
        stat_result=path.stat(),
        media_type=media_type,
        headers={
            "Cache-Control": PRIVATE_IMMUTABLE,
            # Already compressed (a PDF, a PMTiles archive): an outer gzip would
            # only cost time, drop the Content-Length a download's progress
            # needs, and move the offsets a Range request names.
            "Content-Encoding": "identity",
        },
        **kwargs,
    )
    return not_modified(request, response.headers) or response


__all__ = ["content_disposition", "file_response", "geojson_file", "immutable_file"]
