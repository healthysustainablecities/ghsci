"""``GET /api/v1/projects/{project_id}/attribution`` — the credits of the
project's published figures (``ghsci.catalog.attribution``).

The results map's attribution control reads it, so the map credits the data it
draws from the same registry the report and the downloads print: OpenStreetMap
with the ODbL notice, the population dataset with its DOI, each timetable with
its licence or "licence not stated". The CSV download names it as its
``describedby``.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.attribution import published_credits
from ghsci.api.dependencies import ReadableProjectBackendDep, get_db_gate
from ghsci.api.etag import etagged_json
from ghsci.catalog.attribution import Credit

router = APIRouter(prefix="/api/v1/projects", tags=["attribution"])

# Project-scoped and changed by any apply, so revalidate every time but still let
# a 304 skip the body (the assets route's policy).
_CACHE_CONTROL = "private, max-age=0, must-revalidate"


class AttributionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    credits: list[Credit]
    """OpenStreetMap first, then the population dataset, each timetable in the
    settings' order, and the reference benchmarks."""


@router.get(
    "/{project_id}/attribution",
    status_code=status.HTTP_200_OK,
    response_model=AttributionResponse,
)
async def get_attribution(
    project_id: UUID, project_backend: ReadableProjectBackendDep, request: Request
) -> Response:
    """The credits of the data the project's published figures were computed
    from, as each source's licence asks. 409 ``pipeline_running`` while a run
    holds the project DB."""

    def _read() -> AttributionResponse:
        return AttributionResponse(
            credits=published_credits(request, project_id, project_backend)
        )

    body = await get_db_gate(request).run(_read, label="attribution:read")
    return etagged_json(
        body.model_dump(mode="json"), request, cache_control=_CACHE_CONTROL
    )


__all__ = ["router"]
