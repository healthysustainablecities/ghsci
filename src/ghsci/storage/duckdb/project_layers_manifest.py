"""DuckDB ``ProjectLayersManifestRepository`` — global table."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import duckdb

from ghsci.storage.ids import ProjectId


class DuckdbProjectLayersManifestRepository:
    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self._con = con

    def put(
        self,
        *,
        project_id: ProjectId,
        version: str,
        manifest_json: dict[str, Any],
    ) -> None:
        # Single-statement upsert (INSERT … ON CONFLICT) — no atomic() needed
        # (that guard is for multi-statement writes only).
        self._con.execute(
            "INSERT INTO project_layers_manifest "
            "(project_id, version, manifest_json, built_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (project_id, version) DO UPDATE SET "
            "manifest_json = EXCLUDED.manifest_json, built_at = EXCLUDED.built_at",
            [project_id, version, json.dumps(manifest_json), datetime.now(UTC)],
        )

    def get(self, project_id: ProjectId) -> dict[str, Any] | None:
        row = self._con.execute(
            "SELECT manifest_json FROM project_layers_manifest "
            "WHERE project_id = ? ORDER BY built_at DESC LIMIT 1",
            [project_id],
        ).fetchone()
        if row is None:
            return None
        # DuckDB returns a JSON column as a text payload; tolerate a dict too.
        payload = row[0]
        if isinstance(payload, str):
            return json.loads(payload)  # type: ignore[no-any-return]
        return payload  # type: ignore[no-any-return]

    def delete(self, project_id: ProjectId) -> None:
        # All build-version rows for the project (single statement → no atomic()).
        self._con.execute(
            "DELETE FROM project_layers_manifest WHERE project_id = ?",
            [project_id],
        )
