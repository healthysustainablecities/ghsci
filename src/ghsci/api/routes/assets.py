"""``GET /api/v1/projects/{project_id}/assets`` — the project's file-asset
inventory (the "Data" page).

Lists ``catalog.file_asset`` rows (newest-first), each joined with its
``catalog.data_source`` citation block so the UI can show provenance
(provider, title, license, attribution) next to the file facts (name, size,
sha256, zone, retrieved-at). Raw-zone rows are written by the loader runner
at ingest time (``LoaderRunner._record_file_assets``); ``?zone=raw`` is the
raw-data inventory. Metadata only — raw bytes are not rendered or served.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import PurePath
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, ConfigDict

from ghsci.api.errors import PipelineRunningError
from ghsci.api.project_db import apply_in_flight_run, open_project_backend_or_404
from ghsci.storage.errors import NotFoundError
from ghsci.storage.interfaces.file_asset import FileAssetZone

router = APIRouter(prefix="/api/v1/projects", tags=["assets"])

_log = logging.getLogger(__name__)


class AssetItem(BaseModel):
    """One file asset + its source's citation block."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    zone: FileAssetZone
    file_name: str
    storage_uri: str
    format: str
    sha256: str | None = None
    size_bytes: int | None = None
    retrieved_at: datetime
    provider: str | None = None
    title: str | None = None
    license: str | None = None
    attribution: str | None = None
    source_slot: str | None = None
    ingestion_run_id: UUID | None = None
    metadata: dict[str, Any] = {}


class AssetListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AssetItem]


@router.get("/{project_id}/assets", status_code=status.HTTP_200_OK)
def list_assets(
    project_id: UUID,
    request: Request,
    zone: Annotated[FileAssetZone | None, Query()] = None,
) -> AssetListResponse:
    """The project's file-asset inventory, newest-first; ``zone`` filters to
    one medallion zone. 409 ``pipeline_running`` while a run holds the
    project DB."""
    if apply_in_flight_run(request, project_id) is not None:
        raise PipelineRunningError(str(project_id))

    project_backend = open_project_backend_or_404(request, project_id)
    items: list[AssetItem] = []
    for row in project_backend.file_asset.list_assets(zone=zone):
        source: Any = None
        if row.source_id is not None:
            try:
                source = project_backend.source_catalog.get(row.source_id)
            except NotFoundError:
                source = None  # dangling source ref: show the file facts alone
        file_name = (
            str(row.metadata_json.get("original_name"))
            if row.metadata_json.get("original_name")
            else PurePath(row.storage_uri).name
        )
        items.append(
            AssetItem(
                id=row.id,
                zone=row.zone,
                file_name=file_name,
                storage_uri=row.storage_uri,
                format=row.format,
                sha256=row.sha256,
                size_bytes=row.size_bytes,
                retrieved_at=row.created_at,
                provider=source.provider if source is not None else None,
                title=source.title if source is not None else None,
                license=source.license if source is not None else None,
                attribution=source.attribution if source is not None else None,
                source_slot=source.slot_name if source is not None else None,
                ingestion_run_id=row.ingestion_run_id,
                metadata=dict(row.metadata_json),
            )
        )
    return AssetListResponse(items=items)


__all__ = ["router"]
