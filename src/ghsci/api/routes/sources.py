"""``GET /api/v1/projects/{project_id}/sources`` — the data behind the project's
results (the Data page): what each source is used for, how to cite and credit it, and
the facts of the copy that was read.

Read from the record the published data preparation left (``workflow.provenance``),
which is in the control plane: a run in progress neither delays it nor changes it.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.dependencies import get_control_plane, get_db_gate
from ghsci.api.etag import NOT_MODIFIED, PRIVATE_REVALIDATE, etagged_json
from ghsci.api.map_generation import published_snapshot
from ghsci.catalog.data_sources import DataSource, data_sources
from ghsci.indicators.display import resolve_display
from ghsci.indicators.metrics import published_metrics
from ghsci.storage.ids import ProjectId
from ghsci.workflow.publication import data_reset

router = APIRouter(prefix="/api/v1/projects", tags=["sources"])


class DataSourcesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    prepared_at: datetime | None = None
    """When the data were last prepared; null before they ever were."""
    sources: list[DataSource] | None = None
    """Null when the data were prepared before runs recorded what they read."""


def _computed_topics(config: dict[str, Any]) -> set[str]:
    """The topics with a figure the settings leave on."""
    choices = (config.get("indicators") or {}).get("display") or {}
    display = resolve_display(choices, strict=False)
    return {m.topic for m in published_metrics() if display[m.key].display != "off"}


@router.get(
    "/{project_id}/sources",
    status_code=status.HTTP_200_OK,
    response_model=DataSourcesResponse,
    responses=NOT_MODIFIED,
)
async def list_sources(project_id: UUID, request: Request) -> Response:
    """The sources of the results the project publishes now, one row each."""

    def _read() -> DataSourcesResponse:
        plane = get_control_plane(request)
        plane.project_config.get_project(ProjectId(project_id))  # 404 if unknown
        found = published_snapshot(plane, project_id)
        if found is None or data_reset(found[0].state):
            return DataSourcesResponse()
        published, snapshot = found
        # A run that only computed indicators used the same data under later settings.
        computed = published_snapshot(plane, project_id, "indicator_computation")
        if computed and computed[0].output.created_at > published.output.created_at:
            snapshot = computed[1]
        record = (published.output.artifact_manifest_json or {}).get("provenance")
        return DataSourcesResponse(
            prepared_at=published.output.created_at,
            sources=data_sources(
                record,
                json.loads(snapshot.resolved_sources_json),
                _computed_topics(json.loads(snapshot.config_json)),
            )
            if record
            else None,
        )

    body = await get_db_gate(request).run(_read, label="sources:read")
    return etagged_json(
        body.model_dump(mode="json"), request, cache_control=PRIVATE_REVALIDATE
    )


__all__ = ["router"]
