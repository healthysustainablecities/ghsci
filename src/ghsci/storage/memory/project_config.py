"""In-memory ``ProjectConfigRepository`` — first port to ship a real impl.

Used by Tier 3 contract tests today and by the FastAPI ``/projects``
endpoints in M1 until the DuckDB adapter lands in M4.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from uuid import uuid4

from ghsci.catalog.resolution import (
    hash_project_config,
    resolve_project_sources_json,
)
from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    ProjectRecord,
    SnapshotSource,
    UnknownProjectError,
    UnknownSnapshotError,
)


class InMemoryProjectConfigRepository:
    """Simple dict-backed implementation of ``ProjectConfigRepository``."""

    def __init__(self) -> None:
        self._projects: dict[ProjectId, ProjectRecord] = {}
        self._drafts: dict[ProjectId, dict[str, object]] = {}
        self._snapshots: dict[ConfigSnapshotId, ConfigSnapshot] = {}
        self._by_project: dict[ProjectId, list[ConfigSnapshotId]] = defaultdict(list)
        self._by_hash: dict[tuple[ProjectId, str], ConfigSnapshotId] = {}
        self._versions: dict[ProjectId, int] = defaultdict(int)

    def save_intent(
        self, project_id: ProjectId, config: ProjectConfig
    ) -> ProjectRecord:
        existing = self._projects.get(project_id)
        if existing is None:
            record = ProjectRecord(
                id=project_id,
                codename=config.codename,
                name=config.name,
                created_at=datetime.now(UTC),
            )
        else:
            record = existing.model_copy(
                update={"codename": config.codename, "name": config.name}
            )
        self._projects[project_id] = record
        return record

    def create_snapshot(
        self,
        project_id: ProjectId,
        config: ProjectConfig,
        *,
        source: SnapshotSource,
        code_version: str,
        created_by: str | None = None,
    ) -> ConfigSnapshot:
        if project_id not in self._projects:
            raise UnknownProjectError(str(project_id))

        canonical_json, config_hash = hash_project_config(config)
        cached = self._by_hash.get((project_id, config_hash))
        if cached is not None:
            return self._snapshots[cached]

        resolved_sources_json = resolve_project_sources_json(config)
        self._versions[project_id] += 1
        snapshot = ConfigSnapshot(
            id=ConfigSnapshotId(uuid4()),
            project_id=project_id,
            config_version=self._versions[project_id],
            config_hash=config_hash,
            config_json=canonical_json,
            resolved_sources_json=resolved_sources_json,
            source=source,
            code_version=code_version,
            created_by=created_by,
            created_at=datetime.now(UTC),
        )
        self._snapshots[snapshot.id] = snapshot
        self._by_project[project_id].append(snapshot.id)
        self._by_hash[(project_id, config_hash)] = snapshot.id
        return snapshot

    def get_project(self, project_id: ProjectId) -> ProjectRecord:
        try:
            return self._projects[project_id]
        except KeyError as exc:
            raise UnknownProjectError(str(project_id)) from exc

    def list_projects(self) -> list[ProjectRecord]:
        return sorted(self._projects.values(), key=lambda r: r.created_at, reverse=True)

    def save_draft(
        self,
        project_id: ProjectId,
        *,
        name: str,
        codename: str,
        config: dict[str, object],
    ) -> ProjectRecord:
        existing = self._projects.get(project_id)
        if existing is None:
            record = ProjectRecord(
                id=project_id,
                codename=codename,
                name=name,
                created_at=datetime.now(UTC),
            )
        else:
            record = existing.model_copy(update={"codename": codename, "name": name})
        self._projects[project_id] = record
        self._drafts[project_id] = config
        return record

    def get_draft(self, project_id: ProjectId) -> dict[str, object] | None:
        return self._drafts.get(project_id)

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        try:
            return self._snapshots[snapshot_id]
        except KeyError as exc:
            raise UnknownSnapshotError(str(snapshot_id)) from exc

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        ids = self._by_project.get(project_id, [])
        return [self._snapshots[i] for i in reversed(ids)]


__all__ = ["InMemoryProjectConfigRepository"]
