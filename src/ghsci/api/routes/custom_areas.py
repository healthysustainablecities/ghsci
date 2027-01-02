"""The custom-areas preview endpoint."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.concurrency import run_in_threadpool

from ghsci.api.auth_dependencies import request_owner_id
from ghsci.api.custom_area_service import (
    CustomAreasPreview,
    CustomAreasPreviewRequest,
    preview_custom_areas,
)
from ghsci.api.dependencies import get_deployment, run_with_geocoder
from ghsci.api.openapi import problem_responses
from ghsci.geocoding import GeocodingService

router = APIRouter(prefix="/api/v1/custom-areas", tags=["custom-areas"])


@router.post(
    "/preview",
    status_code=status.HTTP_200_OK,
    response_model=CustomAreasPreview,
    responses=problem_responses(422),
)
async def preview_area_file(
    request: Request, body: CustomAreasPreviewRequest
) -> dict[str, Any]:
    """A file of custom areas over the draft region, as the run would read it."""
    deployment = get_deployment(request)
    owner_id = request_owner_id(request)

    def _preview(geocoder: GeocodingService | None) -> CustomAreasPreview:
        return preview_custom_areas(
            body, geocoder=geocoder, deployment=deployment, owner_id=owner_id
        )

    if body.region.kind == "place":
        result = await run_with_geocoder(request, _preview)
    else:
        result = await run_in_threadpool(_preview, None)
    return result.model_dump(mode="json")
