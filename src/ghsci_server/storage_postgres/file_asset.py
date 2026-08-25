"""Postgres ``FileAssetRepository``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    DataSourceId,
    FileAssetId,
    IngestionRunId,
    ProjectId,
    new_row_id,
)
from ghsci.storage.interfaces.file_asset import FileAssetRow, FileAssetZone
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, source_id, ingestion_run_id, zone, storage_uri, format, crs, resolution, "
    "bounds_json, sha256, size_bytes, metadata_json, created_at"
)


def _row(d: dict[str, Any]) -> FileAssetRow:
    return FileAssetRow(
        id=FileAssetId(d["id"]),
        source_id=(
            DataSourceId(d["source_id"]) if d["source_id"] is not None else None
        ),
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
        bounds_json=json_or(d["bounds_json"], {}),
        sha256=d["sha256"],
        size_bytes=d["size_bytes"],
        metadata_json=json_or(d["metadata_json"], {}),
        created_at=d["created_at"],
    )


class PostgresFileAssetRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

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
        # Idempotent on storage_uri in one statement, against
        # ux_file_asset_storage_uri. Project-scoped, unlike the baseline's global
        # UNIQUE (storage_uri): under one shared schema every project holds the
        # same relative paths (ADR 0008 D2), so a global rule would let the first
        # project to register `raw/region.gpkg` own it for the whole server.
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "INSERT INTO file_asset (id, project_id, source_id, "
                "ingestion_run_id, zone, storage_uri, format, crs, resolution, "
                "bounds_json, sha256, size_bytes, metadata_json, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (project_id, storage_uri) DO NOTHING "
                f"RETURNING {_COLUMNS}",
                (
                    new_row_id(),
                    self._project_id,
                    source_id,
                    ingestion_run_id,
                    zone,
                    storage_uri,
                    format,
                    crs,
                    resolution,
                    Jsonb(bounds_json or {}),
                    sha256,
                    size_bytes,
                    Jsonb(metadata_json or {}),
                    datetime.now(UTC),
                ),
            )
            inserted = cur.fetchone()
            if inserted is not None:
                return _row(inserted)
            cur.execute(
                f"SELECT {_COLUMNS} FROM file_asset "
                "WHERE project_id = %s AND storage_uri = %s",
                (self._project_id, storage_uri),
            )
            existing = cur.fetchone()
        assert existing is not None, "ON CONFLICT fired, so the row exists"
        return _row(existing)

    def get(self, asset_id: FileAssetId) -> FileAssetRow:
        row = self._one(
            f"SELECT {_COLUMNS} FROM file_asset WHERE project_id = %s AND id = %s",
            (self._project_id, asset_id),
        )
        if row is None:
            raise NotFoundError(str(asset_id))
        return row

    def list_by_run(self, ingestion_run_id: IngestionRunId) -> list[FileAssetRow]:
        return self._all(
            f"SELECT {_COLUMNS} FROM file_asset "
            "WHERE project_id = %s AND ingestion_run_id = %s ORDER BY created_at",
            (self._project_id, ingestion_run_id),
        )

    def list_assets(self, *, zone: FileAssetZone | None = None) -> list[FileAssetRow]:
        clause = "AND zone = %s " if zone is not None else ""
        params: list[Any] = [self._project_id, *([zone] if zone is not None else [])]
        return self._all(
            f"SELECT {_COLUMNS} FROM file_asset WHERE project_id = %s "
            f"{clause}ORDER BY created_at DESC",
            tuple(params),
        )

    # -- internals ---------------------------------------------------

    def _one(self, query: str, params: tuple[Any, ...]) -> FileAssetRow | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            row = cur.fetchone()
        return None if row is None else _row(row)

    def _all(self, query: str, params: tuple[Any, ...]) -> list[FileAssetRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            return [_row(r) for r in cur.fetchall()]


__all__ = ["PostgresFileAssetRepository"]
