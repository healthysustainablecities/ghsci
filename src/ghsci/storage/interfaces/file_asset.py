"""``FileAssetRepository`` — ``catalog.file_asset``.

Registers durable files (Raw, Standardized, materialization, report
output). Files are assets, not canonical results; see
``06_CANONICAL_DATA_MODEL.md`` ``catalog.file_asset``. Backend handle
is project-scoped; ``project_id`` is not a method parameter.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import DataSourceId, FileAssetId, IngestionRunId

# The four medallion zones plus reporting output, per
# 05_DATA_PIPELINE.md.
FileAssetZone = Literal["raw", "standardized", "curated", "serving", "report"]


class FileAssetRow(BaseModel):
    """One row from ``catalog.file_asset``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: FileAssetId
    source_id: DataSourceId | None = None
    ingestion_run_id: IngestionRunId | None = None
    zone: FileAssetZone
    storage_uri: str
    format: str
    crs: str | None = None
    resolution: str | None = None
    bounds_json: dict[str, Any] = {}
    sha256: str | None = None
    size_bytes: int | None = None
    metadata_json: dict[str, Any] = {}
    created_at: datetime


class FileAssetRepository(Protocol):
    """Operation-shaped registry for ``catalog.file_asset``."""

    def register_file_asset(
        self,
        *,
        source_id: DataSourceId | None,
        ingestion_run_id: IngestionRunId | None,
        zone: FileAssetZone,
        storage_uri: str,
        format: str,
        crs: str | None = None,
        resolution: str | None = None,
        bounds_json: dict[str, Any] | None = None,
        sha256: str | None = None,
        size_bytes: int | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> FileAssetRow:
        """Idempotent on ``storage_uri``."""

    def get(self, asset_id: FileAssetId) -> FileAssetRow:
        """Single-row fetch. Raises ``NotFoundError``."""

    def list_by_run(self, ingestion_run_id: IngestionRunId) -> list[FileAssetRow]:
        """All assets produced by one ingestion run."""

    def list_assets(self, *, zone: FileAssetZone | None = None) -> list[FileAssetRow]:
        """All assets in the project, newest-first. ``zone`` filters to one
        medallion zone (``zone="raw"`` = the raw-data inventory)."""


__all__ = ["FileAssetRepository", "FileAssetRow", "FileAssetZone"]
