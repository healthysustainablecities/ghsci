"""File downloads: one way to name the file a response is saved (or shown) as.

Every route that hands the user a file it built in memory (a CSV, a GeoJSON
collection, a card, a snapshot) answers through :func:`file_response`, so the
``Content-Disposition`` header is built in one place. Files served from disk go
through Starlette's ``FileResponse``, which builds the header itself.
"""

from __future__ import annotations

import json
from typing import Any, Literal
from urllib.parse import quote

from fastapi import Response


def file_response(
    content: bytes | str,
    *,
    media_type: str,
    filename: str,
    disposition: Literal["attachment", "inline"] = "attachment",
    headers: dict[str, str] | None = None,
) -> Response:
    """``content`` as a file named ``filename``: saved (``attachment``) or shown
    in the browser (``inline``). Filenames use the same RFC 5987 encoding as
    Starlette's disk downloads, including Unicode and header metacharacters."""
    encoded = quote(filename)
    content_disposition = (
        f"{disposition}; filename*=utf-8''{encoded}"
        if encoded != filename
        else f'{disposition}; filename="{filename}"'
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition,
            **(headers or {}),
        },
    )


def geojson_file(collection: dict[str, Any], filename: str) -> Response:
    """A GeoJSON ``FeatureCollection`` (foreign members included) as a download."""
    return file_response(
        json.dumps(collection), media_type="application/geo+json", filename=filename
    )


__all__ = ["file_response", "geojson_file"]
