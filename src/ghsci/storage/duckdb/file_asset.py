"""DuckDB-backed ``FileAssetRepository``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import DataSourceId, FileAssetId, IngestionRunId
from ghsci.storage.interfaces.file_asset import FileAssetRow, FileAssetZone

_COLUMNS = (
    "id, source_id, ingestion_run_id, zone, storage_uri, format, "
    "crs, resolution, bounds_json, sha256, size_bytes, metadata_json, "
    "created_at"
)


def _row_from_tuple(row: tuple[Any, ...]) -> FileAssetRow:
    return FileAssetRow(
        id=FileAssetId(row[0]),
        source_id=DataSourceId(row[1]) if row[1] is not None else None,
        ingestion_run_id=IngestionRunId(row[2]) if row[2] is not None else None,
        zone=row[3],
        storage_uri=row[4],
        format=row[5],
        crs=row[6],
        resolution=row[7],
        bounds_json=json.loads(row[8]) if isinstance(row[8], str) else row[8],
        sha256=row[9],
        size_bytes=row[10],
        metadata_json=json.loads(row[11]) if isinstance(row[11], str) else row[11],
        created_at=row[12],
    )


class DuckdbFileAssetRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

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
        existing = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.file_asset WHERE storage_uri = ?",
            [storage_uri],
        ).fetchone()
        if existing is not None:
            return _row_from_tuple(existing)

        new_id = uuid4()
        now = datetime.now(UTC)
        self._con.execute(
            f"INSERT INTO catalog.file_asset ({_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                str(new_id),
                str(source_id) if source_id else None,
                str(ingestion_run_id) if ingestion_run_id else None,
                zone,
                storage_uri,
                format,
                crs,
                resolution,
                json.dumps(bounds_json or {}),
                sha256,
                size_bytes,
                json.dumps(metadata_json or {}),
                now,
            ],
        )
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.file_asset WHERE id = ?",
            [str(new_id)],
        ).fetchone()
        assert row is not None
        return _row_from_tuple(row)

    def get(self, asset_id: FileAssetId) -> FileAssetRow:
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.file_asset WHERE id = ?",
            [str(asset_id)],
        ).fetchone()
        if row is None:
            raise NotFoundError(str(asset_id))
        return _row_from_tuple(row)

    def list_by_run(self, ingestion_run_id: IngestionRunId) -> list[FileAssetRow]:
        rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.file_asset "
            "WHERE ingestion_run_id = ? ORDER BY created_at",
            [str(ingestion_run_id)],
        ).fetchall()
        return [_row_from_tuple(r) for r in rows]

    def list_assets(self, *, zone: FileAssetZone | None = None) -> list[FileAssetRow]:
        zone_clause = "WHERE zone = ? " if zone is not None else ""
        params = [zone] if zone is not None else []
        rows = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.file_asset "
            f"{zone_clause}"
            "ORDER BY created_at DESC",
            params,
        ).fetchall()
        return [_row_from_tuple(r) for r in rows]


__all__ = ["DuckdbFileAssetRepository"]
