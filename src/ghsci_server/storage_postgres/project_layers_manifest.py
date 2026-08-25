"""Postgres ``ProjectLayersManifestRepository`` — global table."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage.ids import ProjectId
from ghsci_server.storage_postgres._connection import PostgresConnections


class PostgresProjectLayersManifestRepository:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

    def put(
        self, *, project_id: ProjectId, version: str, manifest_json: dict[str, Any]
    ) -> None:
        with self._connections.connection() as conn:
            conn.execute(
                "INSERT INTO project_layers_manifest "
                "(project_id, version, manifest_json, built_at) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (project_id, version) DO UPDATE SET "
                "manifest_json = EXCLUDED.manifest_json, built_at = EXCLUDED.built_at",
                (project_id, version, Jsonb(manifest_json), datetime.now(UTC)),
            )

    def get(self, project_id: ProjectId) -> dict[str, Any] | None:
        with self._connections.connection() as conn:
            row = conn.execute(
                "SELECT manifest_json FROM project_layers_manifest "
                "WHERE project_id = %s ORDER BY built_at DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        # No str/dict branch here. The baseline needs one because DuckDB hands a
        # JSON column back as a text payload; psycopg decodes JSONB to a Python
        # object, so the only case left is the row being absent.
        return None if row is None else dict(row[0])

    def delete(self, project_id: ProjectId) -> None:
        with self._connections.connection() as conn:
            conn.execute(
                "DELETE FROM project_layers_manifest WHERE project_id = %s",
                (project_id,),
            )
