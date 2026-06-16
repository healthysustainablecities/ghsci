"""In-memory ``FileAssetRepository``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import DataSourceId, FileAssetId, IngestionRunId
from ghsci.storage.interfaces.file_asset import FileAssetRow, FileAssetZone


class InMemoryFileAssetRepository:
    def __init__(self) -> None:
        self._rows: dict[FileAssetId, FileAssetRow] = {}
        self._by_uri: dict[str, FileAssetId] = {}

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
        existing_id = self._by_uri.get(storage_uri)
        if existing_id is not None:
            return self._rows[existing_id]

        row = FileAssetRow(
            id=FileAssetId(uuid4()),
            source_id=source_id,
            ingestion_run_id=ingestion_run_id,
            zone=zone,
            storage_uri=storage_uri,
            format=format,
            crs=crs,
            resolution=resolution,
            bounds_json=dict(bounds_json or {}),
            sha256=sha256,
            size_bytes=size_bytes,
            metadata_json=dict(metadata_json or {}),
            created_at=datetime.now(UTC),
        )
        self._rows[row.id] = row
        self._by_uri[storage_uri] = row.id
        return row

    def get(self, asset_id: FileAssetId) -> FileAssetRow:
        try:
            return self._rows[asset_id]
        except KeyError as exc:
            raise NotFoundError(str(asset_id)) from exc

    def list_by_run(self, ingestion_run_id: IngestionRunId) -> list[FileAssetRow]:
        return sorted(
            (r for r in self._rows.values() if r.ingestion_run_id == ingestion_run_id),
            key=lambda r: r.created_at,
        )

    def list_assets(self, *, zone: FileAssetZone | None = None) -> list[FileAssetRow]:
        return sorted(
            (r for r in self._rows.values() if zone is None or r.zone == zone),
            key=lambda r: r.created_at,
            reverse=True,
        )


__all__ = ["InMemoryFileAssetRepository"]
