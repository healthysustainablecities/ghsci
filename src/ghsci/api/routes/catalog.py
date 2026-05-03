"""``/api/v1/catalog/*`` — read-only Layer A2 surface.

Per ``docs/architecture/17_API_DESIGN.md``: ETag + ``Cache-Control:
public, max-age=300, must-revalidate``. Catalog values change only on
app release, so a 5-minute client cache is generous and the endpoint is
cheap to serve.

M1 ships ``presets``, ``loaders``, ``enums``. Other catalog endpoints
(``indicators``, ``reports``, ``feature-types``, ``loader-configs``,
``data-sources``) ship as their underlying registries fill in (M5+).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import APIRouter, Query, Request, Response, status

from ghsci.catalog import (
    DatasetPreset,
    EnumsPayload,
    LoaderEntry,
    enums_payload,
    loader_registry,
    preset_registry,
)

router = APIRouter(prefix="/api/v1/catalog", tags=["catalog"])

_CACHE_CONTROL = "public, max-age=300, must-revalidate"


def _etagged(payload: Any, request: Request) -> Response:
    body = json.dumps(payload, default=str, sort_keys=True).encode("utf-8")
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    if request.headers.get("if-none-match") == etag:
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": etag, "Cache-Control": _CACHE_CONTROL},
        )
    return Response(
        content=body,
        media_type="application/json",
        headers={"ETag": etag, "Cache-Control": _CACHE_CONTROL},
    )


@router.get("/presets")
def list_presets(
    request: Request,
    loader: str | None = Query(default=None),
) -> Response:
    items: list[DatasetPreset] = preset_registry.list(loader=loader)
    payload = {"items": [p.model_dump(mode="json") for p in items]}
    return _etagged(payload, request)


@router.get("/loaders")
def list_loaders(request: Request) -> Response:
    items: list[LoaderEntry] = loader_registry.list()
    payload = {"items": [entry.model_dump(mode="json") for entry in items]}
    return _etagged(payload, request)


@router.get("/enums")
def get_enums(request: Request) -> Response:
    payload: EnumsPayload = enums_payload()
    return _etagged(payload.model_dump(mode="json"), request)
