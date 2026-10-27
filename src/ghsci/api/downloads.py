"""File downloads: one way to name the file a response is saved (or shown) as.

Every route that hands the user a file it built in memory (a CSV, a GeoJSON
collection, a card, a snapshot) answers through :func:`file_response`, so the
``Content-Disposition`` header is built in one place. Files served from disk go
through Starlette's ``FileResponse``, which builds the header itself.
"""

from __future__ import annotations

import json
from typing import Any, Literal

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
    in the browser (``inline``). ``filename`` is built by the route from slugs,
    ids and timestamps, never from free text, so it needs no escaping."""
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'{disposition}; filename="{filename}"',
            **(headers or {}),
        },
    )


def geojson_file(collection: dict[str, Any], filename: str) -> Response:
    """A GeoJSON ``FeatureCollection`` (foreign members included) as a download."""
    return file_response(
        json.dumps(collection), media_type="application/geo+json", filename=filename
    )


__all__ = ["file_response", "geojson_file"]
