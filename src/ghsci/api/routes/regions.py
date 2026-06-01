"""Region preview and current-region endpoints."""

from __future__ import annotations

import json
from json import JSONDecodeError
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool

from ghsci.api.body import JsonParseError
from ghsci.api.region_service import (
    CurrentRegionResponse,
    PlaceResolveRequest,
    PlaceResolveResponse,
    RegionPreviewRequest,
    RegionSummary,
    current_region_response,
    preview_region,
    resolve_place,
    response_etag,
)
from ghsci.geocoding import GeocodingService
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId

router = APIRouter(prefix="/api/v1/regions", tags=["regions"])
project_router = APIRouter(prefix="/api/v1/projects", tags=["regions"])

_CURRENT_REGION_CACHE_CONTROL = "private, max-age=0, must-revalidate"


async def _json_model(request: Request, model: type[Any]) -> Any:
    try:
        payload = await request.json()
    except JSONDecodeError as exc:
        raise JsonParseError(str(exc)) from exc
    return model.model_validate(payload)


def _json_response(payload: dict[str, Any], *, status_code: int = 200) -> Response:
    return Response(
        content=json.dumps(payload, sort_keys=True, default=str).encode("utf-8"),
        status_code=status_code,
        media_type="application/json",
    )


def _geocoder_from_request(request: Request) -> GeocodingService:
    injected: GeocodingService | None = getattr(request.app.state, "geocoder", None)
    if injected is not None:
        return injected
    region_injected: GeocodingService | None = getattr(
        request.app.state, "region_geocoder", None
    )
    if region_injected is not None:
        return region_injected

    from ghsci.geocoding.provider import region_geocoder_from_deployment

    deployment = getattr(request.app.state, "deployment", None)
    geocoder = region_geocoder_from_deployment(deployment or DeploymentConfig())
    request.app.state.region_geocoder = geocoder
    return geocoder


@router.post("/preview", status_code=status.HTTP_200_OK, response_model=RegionSummary)
async def preview(request: Request) -> dict[str, Any]:
    body = await _json_model(request, RegionPreviewRequest)
    geocoder = _geocoder_from_request(request) if body.region.kind == "place" else None
    deployment = getattr(request.app.state, "deployment", None)
    result = await run_in_threadpool(
        preview_region, body, geocoder=geocoder, deployment=deployment
    )
    return result.model_dump(mode="json")


@router.post(
    "/place/resolve",
    status_code=status.HTTP_200_OK,
    response_model=PlaceResolveResponse,
)
async def resolve_place_region(request: Request) -> dict[str, Any]:
    body = await _json_model(request, PlaceResolveRequest)
    result = await run_in_threadpool(
        resolve_place, body, geocoder=_geocoder_from_request(request)
    )
    return result.model_dump(mode="json")


@project_router.get(
    "/{project_id}/region",
    status_code=status.HTTP_200_OK,
    response_model=CurrentRegionResponse,
)
def get_current_region(
    project_id: UUID,
    request: Request,
    include_geometry: bool = Query(default=True),
) -> Response:
    backend = request.app.state.backend
    pid = ProjectId(project_id)
    backend.project_config.get_project(pid)

    project_backend = backend.open_project_backend(pid)
    rows = project_backend.feature.list_current_features(
        feature_type_slug="region", limit=1
    )
    if not rows:
        raise NotFoundError(
            f"project {project_id} has no current region feature",
            context={"project_id": str(project_id), "feature_type_slug": "region"},
        )

    payload = current_region_response(
        rows[0], include_geometry=include_geometry
    ).model_dump(mode="json")
    etag = response_etag(payload)
    headers = {"ETag": etag, "Cache-Control": _CURRENT_REGION_CACHE_CONTROL}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    response = _json_response(payload)
    response.headers.update(headers)
    return response
