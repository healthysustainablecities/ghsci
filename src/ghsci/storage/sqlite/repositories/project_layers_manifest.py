"""SQLite-backed ``ProjectLayersManifestRepository``."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Any

from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite._serde import (
    from_json_text,
    to_json_text,
    to_timestamp_text,
    to_uuid_text,
)
from ghsci.storage.sqlite.transaction import atomic, fetch_one


class SqliteProjectLayersManifestRepository:
    """``project_layers_manifest`` adapter against SQLite."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._con = connection

    def put(
        self,
        *,
        project_id: ProjectId,
        version: str,
        manifest_json: dict[str, Any],
    ) -> None:
        """Insert or replace the materialized manifest for ``(project_id, version)``.

        ``built_at`` is refreshed on conflict, not preserved: ``get`` returns the
        row with the latest ``built_at``, so keeping the original timestamp on a
        rebuild would let an older version win the ordering.
        """

        with atomic(self._con):
            self._con.execute(
                "INSERT INTO project_layers_manifest "
                "(project_id, version, manifest_json, built_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (project_id, version) DO UPDATE SET "
                "manifest_json = excluded.manifest_json, built_at = excluded.built_at",
                (
                    to_uuid_text(project_id),
                    version,
                    to_json_text(manifest_json),
                    to_timestamp_text(datetime.now(UTC)),
                ),
            )

    def get(self, project_id: ProjectId) -> dict[str, Any] | None:
        row = fetch_one(
            self._con,
            "SELECT manifest_json FROM project_layers_manifest WHERE project_id = ? "
            "ORDER BY built_at DESC LIMIT 1",
            (to_uuid_text(project_id),),
        )
        if row is None:
            return None
        parsed: dict[str, Any] = from_json_text(row["manifest_json"])
        return parsed

    def delete(self, project_id: ProjectId) -> None:
        with atomic(self._con):
            self._con.execute(
                "DELETE FROM project_layers_manifest WHERE project_id = ?",
                (to_uuid_text(project_id),),
            )


__all__ = ["SqliteProjectLayersManifestRepository"]
