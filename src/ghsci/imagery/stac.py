"""STAC item search over HTTP, every page, and GDAL's settings for reading the items'
cloud-optimised GeoTIFFs. Shared by the report basemap and the imagery loaders."""

from __future__ import annotations

from typing import Any

import httpx

# a server that never completes the handshake (a TLS hello lost in a path-MTU
# black hole) fails each request after this, not after the whole timeout
CONNECT_TIMEOUT_S = 5


def search(url: str, body: dict[str, Any], timeout_s: float) -> list[dict[str, Any]]:
    """Every item a STAC API ``/search`` endpoint returns for ``body``, following
    each page's ``next`` link (with the POST body it carries).

    Raises ``httpx.HTTPError`` for a failed request, ``ValueError`` for a reply
    that is not JSON, and ``KeyError`` for one with no ``features``."""
    next_url: str | None = url
    next_body: dict[str, Any] | None = body
    items: list[dict[str, Any]] = []
    while next_url:
        page = httpx.post(next_url, json=next_body, timeout=timeout_s)
        page.raise_for_status()
        found = page.json()
        items += found["features"]
        more = [link for link in found.get("links", []) if link["rel"] == "next"]
        next_url, next_body = (
            (more[0]["href"], more[0].get("body")) if more else (None, None)
        )
    return items


def by_id(
    url: str, collection: str, ids: list[str], timeout_s: float
) -> list[dict[str, Any]]:
    """The items of ``collection`` named by ``ids``, in that order; an id the API no
    longer holds is absent."""
    if not ids:
        return []
    body = {"collections": [collection], "ids": ids, "limit": 200}
    found = {str(item["id"]): item for item in search(url, body, timeout_s)}
    return [found[i] for i in ids if i in found]


def item_crs(item: dict[str, Any]) -> str:
    """The CRS of an item's pixels."""
    props = item["properties"]
    return str(props.get("proj:code") or f"EPSG:{props['proj:epsg']}")


def gdal_env(timeout_s: int) -> dict[str, str]:
    """GDAL's settings for reading imagery over HTTP."""
    return {
        "GDAL_ENABLE_WMS_CACHE": "NO",
        "GDAL_HTTP_TIMEOUT": str(timeout_s),
        "GDAL_HTTP_CONNECTTIMEOUT": str(min(CONNECT_TIMEOUT_S, timeout_s)),
        "GDAL_HTTP_MAX_RETRY": "2",
        "GDAL_HTTP_RETRY_DELAY": "1",
        # a COG's directory is never listed (an S3 prefix holds thousands)
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    }
