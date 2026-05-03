"""In-memory ``ProjectConfigRepository`` — first port to ship a real impl.

Used by Tier 3 contract tests today and by the FastAPI ``/projects``
endpoints in M1 until the DuckDB adapter lands in M4.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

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
    """Return (canonical_json, sha256_hex). Stable across processes."""
    payload = config.model_dump_json(by_alias=True)
    return payload, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _resolve_sources(config: ProjectConfig) -> str:
    """Apply ``resolve_source_selection`` to every populated source slot.

    Output is a JSON document with the same shape as ``ProjectSources``
    but with each ``SourceSelection`` replaced by a ``ResolvedSource``
    (params merged + metadata frozen).
    """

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


class InMemoryProjectConfigRepository:
    """Simple dict-backed implementation of ``ProjectConfigRepository``."""

    def __init__(self) -> None:
        self._projects: dict[ProjectId, ProjectRecord] = {}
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

        canonical_json, config_hash = _hash_config(config)
        cached = self._by_hash.get((project_id, config_hash))
        if cached is not None:
            return self._snapshots[cached]

        resolved_sources_json = _resolve_sources(config)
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

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        try:
            return self._snapshots[snapshot_id]
        except KeyError as exc:
            raise UnknownSnapshotError(str(snapshot_id)) from exc

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        ids = self._by_project.get(project_id, [])
        return [self._snapshots[i] for i in reversed(ids)]


__all__ = ["InMemoryProjectConfigRepository"]
