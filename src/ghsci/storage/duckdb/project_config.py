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

import json
from datetime import UTC, datetime
from uuid import uuid4

import duckdb

from ghsci.catalog.resolution import (
    hash_project_config,
    resolve_project_sources_json,
)
from ghsci.settings import ProjectConfig
from ghsci.storage.errors import codename_conflict
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    ProjectRecord,
    SnapshotSource,
    UnknownProjectError,
    UnknownSnapshotError,
)


class DuckdbProjectConfigRepository:
    """``projects`` + ``project_config_snapshot`` adapter against DuckDB."""

    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    # --- Helpers ----------------------------------------------------

    def _get_project_record(self, project_id: ProjectId) -> ProjectRecord | None:
        # Read on a per-call cursor: this path is hit concurrently (the map
        # viewport fires many tile requests, each validating the project), and a
        # single DuckDBPyConnection is not safe for concurrent queries
        # ("No open result set" / clobbered result sets). A cursor is an
        # independent connection over the same database — safe for concurrent reads.
        cur = self._con.cursor()
        try:
            row = cur.execute(
                "SELECT id, codename, name, created_at, owner_id "
                "FROM projects WHERE id = ?",
                [str(project_id)],
            ).fetchone()
        finally:
            cur.close()
        if row is None:
            return None
        return ProjectRecord(
            id=ProjectId(row[0]),
            codename=row[1],
            name=row[2],
            created_at=row[3],
            owner_id=row[4],
        )

    def _codename_taken_by_other(self, codename: str, project_id: ProjectId) -> bool:
        """True when a DIFFERENT project already holds ``codename`` (the UNIQUE
        column). The single audit point for codename-collision decisions."""
        return (
            self._con.execute(
                "SELECT 1 FROM projects WHERE codename = ? AND id <> ?",
                [codename, str(project_id)],
            ).fetchone()
            is not None
        )

    def _free_codename(self, codename: str, project_id: ProjectId) -> str:
        """First codename no OTHER project holds: ``codename`` itself, else
        ``{codename}-2``, ``{codename}-3``, …. Keeps the permissive draft
        autosave from 500-ing on the UNIQUE ``codename`` column when several
        blank projects share a default (e.g. ``untitled-project``); the user's
        intended codename still rides in ``draft_config_json`` and is resolved
        authoritatively at apply."""
        candidate = codename
        suffix = 2
        while self._codename_taken_by_other(candidate, project_id):
            candidate = f"{codename}-{suffix}"
            suffix += 1
        return candidate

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
            # Apply is the COMMITTED path: a codename is a meaningful, immutable
            # identity here (unlike the permissive draft, which uniquifies). A
            # collision with another project is a typed 409, not a raw DuckDB
            # UNIQUE 500 — and inside ``open_apply_atomic`` the raise rolls back
            # the whole apply (no orphan project/snapshot/run).
            if self._codename_taken_by_other(config.codename, project_id):
                raise codename_conflict(config.codename)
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
        # Skip the UPDATE when nothing actually changes. DuckDB v1.x
        # blocks UPDATE on FK-referenced parents, and ``projects``
        # is referenced by ``project_config_snapshot.project_id`` as
        # soon as a snapshot exists — even though we're not changing
        # ``id`` here, the row is locked to UPDATE entirely. (Same
        # pattern the run/task migrations 0002 documents.) Skipping
        # the no-op UPDATE preserves DuckDB compatibility AND
        # matches the architecture's intent: project codename/name
        # are immutable post-creation in v1.
        if existing.codename == config.codename and existing.name == config.name:
            return existing
        if config.codename != existing.codename and self._codename_taken_by_other(
            config.codename, project_id
        ):
            raise codename_conflict(config.codename)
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

        canonical_json, config_hash = hash_project_config(config)

        # Idempotency on (project_id, config_hash) — return the prior row.
        existing = self._con.execute(
            "SELECT id FROM project_config_snapshot "
            "WHERE project_id = ? AND config_hash = ?",
            [str(project_id), config_hash],
        ).fetchone()
        if existing is not None:
            return self.get_snapshot(ConfigSnapshotId(existing[0]))

        resolved_sources_json = resolve_project_sources_json(config)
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

    def get_project(self, project_id: ProjectId) -> ProjectRecord:
        record = self._get_project_record(project_id)
        if record is None:
            raise UnknownProjectError(str(project_id))
        return record

    def list_projects(self) -> list[ProjectRecord]:
        rows = self._con.execute(
            "SELECT id, codename, name, created_at, owner_id FROM projects "
            "ORDER BY created_at DESC"
        ).fetchall()
        return [
            ProjectRecord(
                id=ProjectId(r[0]),
                codename=r[1],
                name=r[2],
                created_at=r[3],
                owner_id=r[4],
            )
            for r in rows
        ]

    def save_draft(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
    ) -> ProjectRecord:
        existing = self._get_project_record(project_id)
        payload = json.dumps(config)
        now = datetime.now(UTC)
        if existing is None:
            # A brand-new project: the codename column is UNIQUE, so a default
            # codename shared by several blank projects (``untitled-project``)
            # would 500 here. Uniquify instead — the autosave must never fail.
            codename = self._free_codename(codename, project_id)
            self._con.execute(
                "INSERT INTO projects "
                "(id, codename, name, created_at, draft_config_json) "
                "VALUES (?, ?, ?, ?, ?)",
                [str(project_id), codename, name, now, payload],
            )
            return ProjectRecord(
                id=project_id,
                codename=codename,
                name=name,
                created_at=now,
            )
        # Authoring phase: name + config are freely editable. ``codename`` is a
        # UNIQUE identity column, so a permissive draft autosave must NEVER 500
        # on a clash with another project (the prior bug). Adopt a *changed*
        # codename only when it's free; otherwise keep the existing one — the
        # user's intended codename still rides in ``draft_config_json`` and is
        # resolved authoritatively at apply. (Immutability after the first
        # snapshot is enforced in routes/projects.py apply Phase 2a.)
        new_codename = codename
        if codename != existing.codename:
            clash = self._con.execute(
                "SELECT 1 FROM projects WHERE codename = ? AND id <> ?",
                [codename, str(project_id)],
            ).fetchone()
            if clash is not None:
                new_codename = existing.codename
        self._con.execute(
            "UPDATE projects SET codename = ?, name = ?, draft_config_json = ? "
            "WHERE id = ?",
            [new_codename, name, payload, str(project_id)],
        )
        return existing.model_copy(update={"codename": new_codename, "name": name})

    def get_draft(self, project_id: ProjectId) -> dict[str, object] | None:
        row = self._con.execute(
            "SELECT draft_config_json FROM projects WHERE id = ?",
            [str(project_id)],
        ).fetchone()
        if row is None or row[0] is None:
            return None
        parsed: dict[str, object] = json.loads(row[0])
        return parsed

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

    def delete_project(self, project_id: ProjectId) -> None:
        if self._get_project_record(project_id) is None:
            raise UnknownProjectError(str(project_id))
        # Snapshots first (``project_config_snapshot.project_id`` FKs
        # ``projects(id)``), then the project row. These are deliberately NOT
        # wrapped in ``atomic()``: DuckDB v1.x checks the FK on the parent
        # DELETE against the *child rows deleted in the same transaction* and
        # still raises — so the child delete must auto-commit before the parent
        # delete (verified empirically). A crash between the two leaves a
        # project with no snapshots, which a re-delete cleans up.
        self._con.execute(
            "DELETE FROM project_config_snapshot WHERE project_id = ?",
            [str(project_id)],
        )
        self._con.execute(
            "DELETE FROM projects WHERE id = ?",
            [str(project_id)],
        )


__all__ = ["DuckdbProjectConfigRepository"]
