"""Region preview and current-region endpoints."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.concurrency import run_in_threadpool

from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.dependencies import ReadableProjectBackendDep
from ghsci.api.etag import etagged_json
from ghsci.api.region_service import (
    CurrentRegionResponse,
    PlaceResolveRequest,
    PlaceResolveResponse,
    PlaceSearchRequest,
    PlaceSearchResponse,
    RegionPreviewRequest,
    RegionSummary,
    current_region_response,
    localized_summary,
    preview_region,
    resolve_place,
    search_places,
)
from ghsci.api.vocabulary import LocaleDep
from ghsci.geocoding import GeocodingService
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.errors import NotFoundError

router = APIRouter(prefix="/api/v1/regions", tags=["regions"])
project_router = APIRouter(prefix="/api/v1/projects", tags=["regions"])

_CURRENT_REGION_CACHE_CONTROL = "private, max-age=0, must-revalidate"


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
async def preview(
    request: Request, body: RegionPreviewRequest, locale: LocaleDep
) -> dict[str, Any]:
    # A typed body, not a raw Request read: the model always existed
    # (region_service.RegionPreviewRequest) — taking it as a parameter is what
    # puts the request schema into the OpenAPI document, which is what lets
    # the SPA's generated client type this call instead of casting to never.
    geocoder = (
        _geocoder_from_request(request)
        if body.region.kind == "place" or body.derive_country_code
        else None
    )
    deployment = getattr(request.app.state, "deployment", None)
    result = await run_in_threadpool(
        preview_region,
        body,
        geocoder=geocoder,
        deployment=deployment,
        owner_id=request_owner_id(request),
    )
    # The grid warning in the reader's language: Settings shows it verbatim.
    return localized_summary(result, body.grid_size_m, locale).model_dump(mode="json")


@router.post(
    "/place/search",
    status_code=status.HTTP_200_OK,
    response_model=PlaceSearchResponse,
)
async def search_place_candidates(
    request: Request, body: PlaceSearchRequest
) -> dict[str, Any]:
    """Ranked areal candidates for a place query — the picker's read.

    Separate from ``/place/resolve`` because this one is called per keystroke:
    it must not resolve full geometry, and a no-match is a 200 with an empty
    list rather than an error.
    """
    result = await run_in_threadpool(
        search_places, body, geocoder=_geocoder_from_request(request)
    )
    return result.model_dump(mode="json")


@router.post(
    "/place/resolve",
    status_code=status.HTTP_200_OK,
    response_model=PlaceResolveResponse,
)
async def resolve_place_region(
    request: Request, body: PlaceResolveRequest
) -> dict[str, Any]:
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
    project_backend: ReadableProjectBackendDep,
    request: Request,
    include_geometry: bool = Query(default=True),
) -> Response:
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
