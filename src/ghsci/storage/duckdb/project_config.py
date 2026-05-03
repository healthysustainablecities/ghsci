"""DuckDB-backed ``ProjectConfigRepository``.

Mirrors ``ghsci.storage.memory.project_config.InMemoryProjectConfigRepository``
behavior against a DuckDB connection. Used by the global-tier
DuckdbBackend when ``DeploymentConfig.storage.backend == 'duckdb'``.

Resolution behavior (freezing resolved sources at snapshot time) is
delegated to the same ``ghsci.catalog.resolution.resolve_source_selection``
helper used by the memory backend, so the two implementations
agree on snapshot content byte-for-byte.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import duckdb

from ghsci.catalog.resolution import ResolvedSource, resolve_source_selection
from ghsci.settings import ProjectConfig
from ghsci.settings.sources import SourceSelection
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    ProjectRecord,
    SnapshotSource,
    UnknownProjectError,
    UnknownSnapshotError,
)


def _hash_config(config: ProjectConfig) -> tuple[str, str]:
    """Return (canonical_json, sha256_hex). Identical to memory impl."""
    payload = config.model_dump_json(by_alias=True)
    return payload, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _resolve_sources_json(config: ProjectConfig) -> str:
    """Apply ``resolve_source_selection`` to every populated slot."""

    sources = config.sources
    out: dict[str, Any] = {
        "population": _resolve_one(sources.population),
        "osm": _resolve_one(sources.osm) if sources.osm is not None else None,
        "urban_region": (
            _resolve_one(sources.urban_region)
            if sources.urban_region is not None
            else None
        ),
        "gtfs": [_resolve_one(s) for s in sources.gtfs],
        "custom_data": [_resolve_one(s) for s in sources.custom_data],
    }
    return json.dumps(out, default=str, sort_keys=True)


def _resolve_one(selection: SourceSelection) -> dict[str, Any]:
    resolved: ResolvedSource = resolve_source_selection(selection)
    return resolved.model_dump(mode="json")


class DuckdbProjectConfigRepository:
    """``projects`` + ``project_config_snapshot`` adapter against DuckDB."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    # --- Helpers ----------------------------------------------------

    def _get_project_record(self, project_id: ProjectId) -> ProjectRecord | None:
        row = self._con.execute(
            "SELECT id, codename, name, created_at, owner_id "
            "FROM projects WHERE id = ?",
            [str(project_id)],
        ).fetchone()
        if row is None:
            return None
        return ProjectRecord(
            id=ProjectId(row[0]),
            codename=row[1],
            name=row[2],
            created_at=row[3],
            owner_id=row[4],
        )

    def _next_version(self, project_id: ProjectId) -> int:
        row = self._con.execute(
            "SELECT COALESCE(MAX(config_version), 0) FROM project_config_snapshot "
            "WHERE project_id = ?",
            [str(project_id)],
        ).fetchone()
        prior = int(row[0]) if row else 0
        return prior + 1

    # --- Protocol methods ------------------------------------------

    def save_intent(
        self, project_id: ProjectId, config: ProjectConfig
    ) -> ProjectRecord:
        existing = self._get_project_record(project_id)
        now = datetime.now(UTC)
        if existing is None:
            self._con.execute(
                "INSERT INTO projects (id, codename, name, created_at) "
                "VALUES (?, ?, ?, ?)",
                [str(project_id), config.codename, config.name, now],
            )
            return ProjectRecord(
                id=project_id,
                codename=config.codename,
                name=config.name,
                created_at=now,
            )
        self._con.execute(
            "UPDATE projects SET codename = ?, name = ? WHERE id = ?",
            [config.codename, config.name, str(project_id)],
        )
        return existing.model_copy(
            update={"codename": config.codename, "name": config.name}
        )

    def create_snapshot(
        self,
        project_id: ProjectId,
        config: ProjectConfig,
        *,
        source: SnapshotSource,
        code_version: str,
        created_by: str | None = None,
    ) -> ConfigSnapshot:
        if self._get_project_record(project_id) is None:
            raise UnknownProjectError(str(project_id))

        canonical_json, config_hash = _hash_config(config)

        # Idempotency on (project_id, config_hash) — return the prior row.
        existing = self._con.execute(
            "SELECT id FROM project_config_snapshot "
            "WHERE project_id = ? AND config_hash = ?",
            [str(project_id), config_hash],
        ).fetchone()
        if existing is not None:
            return self.get_snapshot(ConfigSnapshotId(existing[0]))

        resolved_sources_json = _resolve_sources_json(config)
        version = self._next_version(project_id)
        snapshot_id = ConfigSnapshotId(uuid4())
        now = datetime.now(UTC)

        self._con.execute(
            "INSERT INTO project_config_snapshot "
            "(id, project_id, config_version, config_hash, "
            " config_json, resolved_sources_json, "
            " source, code_version, created_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                str(snapshot_id),
                str(project_id),
                version,
                config_hash,
                canonical_json,
                resolved_sources_json,
                source,
                code_version,
                created_by,
                now,
            ],
        )
        return ConfigSnapshot(
            id=snapshot_id,
            project_id=project_id,
            config_version=version,
            config_hash=config_hash,
            config_json=canonical_json,
            resolved_sources_json=resolved_sources_json,
            source=source,
            code_version=code_version,
            created_by=created_by,
            created_at=now,
        )

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        row = self._con.execute(
            "SELECT id, project_id, config_version, config_hash, "
            " config_json, resolved_sources_json, "
            " source, code_version, created_by, created_at "
            "FROM project_config_snapshot WHERE id = ?",
            [str(snapshot_id)],
        ).fetchone()
        if row is None:
            raise UnknownSnapshotError(str(snapshot_id))
        return ConfigSnapshot(
            id=ConfigSnapshotId(row[0]),
            project_id=ProjectId(row[1]),
            config_version=row[2],
            config_hash=row[3],
            config_json=row[4],
            resolved_sources_json=row[5],
            source=row[6],
            code_version=row[7],
            created_by=row[8],
            created_at=row[9],
        )

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        rows = self._con.execute(
            "SELECT id, project_id, config_version, config_hash, "
            " config_json, resolved_sources_json, "
            " source, code_version, created_by, created_at "
            "FROM project_config_snapshot WHERE project_id = ? "
            "ORDER BY created_at DESC, config_version DESC",
            [str(project_id)],
        ).fetchall()
        return [
            ConfigSnapshot(
                id=ConfigSnapshotId(r[0]),
                project_id=ProjectId(r[1]),
                config_version=r[2],
                config_hash=r[3],
                config_json=r[4],
                resolved_sources_json=r[5],
                source=r[6],
                code_version=r[7],
                created_by=r[8],
                created_at=r[9],
            )
            for r in rows
        ]


__all__ = ["DuckdbProjectConfigRepository"]
