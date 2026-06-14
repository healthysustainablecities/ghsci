"""Region preview and current-region endpoints."""

from __future__ import annotations

from json import JSONDecodeError
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool

from ghsci.api.body import JsonParseError
from ghsci.api.errors import PipelineRunningError
from ghsci.api.etag import etagged_json
from ghsci.api.project_db import (
    apply_in_flight_run,
    open_project_backend_or_404,
)
from ghsci.api.region_service import (
    CurrentRegionResponse,
    PlaceResolveRequest,
    PlaceResolveResponse,
    RegionPreviewRequest,
    RegionSummary,
    current_region_response,
    preview_region,
    resolve_place,
)
from ghsci.geocoding import GeocodingService
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.errors import NotFoundError

router = APIRouter(prefix="/api/v1/regions", tags=["regions"])
project_router = APIRouter(prefix="/api/v1/projects", tags=["regions"])

_CURRENT_REGION_CACHE_CONTROL = "private, max-age=0, must-revalidate"


async def _json_model(request: Request, model: type[Any]) -> Any:
    try:
        payload = await request.json()
    except JSONDecodeError as exc:
        raise JsonParseError(str(exc)) from exc
    return model.model_validate(payload)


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
    geocoder = (
        _geocoder_from_request(request)
        if body.region.kind == "place" or body.derive_country_code
        else None
    )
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
    # Guard like the layers routes: while an apply is in flight the worker holds
    # the project DB read-write exclusively, so opening it here collides with its
    # lock — return "pipeline running" until the apply completes (the map refetches
    # the region once the build finishes).
    if apply_in_flight_run(request, project_id) is not None:
        raise PipelineRunningError(str(project_id))
    project_backend = open_project_backend_or_404(request, project_id)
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
    return etagged_json(payload, request, cache_control=_CURRENT_REGION_CACHE_CONTROL)
