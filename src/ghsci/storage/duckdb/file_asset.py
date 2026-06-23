"""DuckDB-backed ``FileAssetRepository``."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb._shared import coerce_json, fetch_all_dicts, fetch_one_dict
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import DataSourceId, FileAssetId, IngestionRunId
from ghsci.storage.interfaces.file_asset import FileAssetRow, FileAssetZone

_COLUMNS = (
    "id, source_id, ingestion_run_id, zone, storage_uri, format, "
    "crs, resolution, bounds_json, sha256, size_bytes, metadata_json, "
    "created_at"
)


def _row_from_dict(d: dict[str, Any]) -> FileAssetRow:
    return FileAssetRow(
        id=FileAssetId(d["id"]),
        source_id=DataSourceId(d["source_id"]) if d["source_id"] is not None else None,
        ingestion_run_id=(
            IngestionRunId(d["ingestion_run_id"])
            if d["ingestion_run_id"] is not None
            else None
        ),
        zone=d["zone"],
        storage_uri=d["storage_uri"],
        format=d["format"],
        crs=d["crs"],
        resolution=d["resolution"],
        bounds_json=coerce_json(d["bounds_json"]),
        sha256=d["sha256"],
        size_bytes=d["size_bytes"],
        metadata_json=coerce_json(d["metadata_json"]),
        created_at=d["created_at"],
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
        existing = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.file_asset WHERE storage_uri = ?",
                [storage_uri],
            )
        )
        if existing is not None:
            return _row_from_dict(existing)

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
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.file_asset WHERE id = ?",
                [str(new_id)],
            )
        )
        assert row is not None
        return _row_from_dict(row)

    def get(self, asset_id: FileAssetId) -> FileAssetRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.file_asset WHERE id = ?",
                [str(asset_id)],
            )
        )
        if row is None:
            raise NotFoundError(str(asset_id))
        return _row_from_dict(row)

    def list_by_run(self, ingestion_run_id: IngestionRunId) -> list[FileAssetRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.file_asset "
                "WHERE ingestion_run_id = ? ORDER BY created_at",
                [str(ingestion_run_id)],
            )
        )
        return [_row_from_dict(d) for d in rows]

    def list_assets(self, *, zone: FileAssetZone | None = None) -> list[FileAssetRow]:
        zone_clause = "WHERE zone = ? " if zone is not None else ""
        params = [zone] if zone is not None else []
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.file_asset "
                f"{zone_clause}"
                "ORDER BY created_at DESC",
                params,
            )
        )
        return [_row_from_dict(d) for d in rows]


__all__ = ["DuckdbFileAssetRepository"]
