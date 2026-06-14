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
from ghsci.settings.draft import normalize_draft
from ghsci.storage.codenames import free_codename
from ghsci.storage.errors import codename_conflict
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
            # Apply is the COMMITTED path: a codename collision with another
            # project is a typed 409 (mirrors the DuckDB UNIQUE constraint),
            # not a silent overwrite. The draft path uniquifies instead.
            if self._codename_taken_by_other(config.codename, project_id):
                raise codename_conflict(config.codename)
            record = ProjectRecord(
                id=project_id,
                codename=config.codename,
                name=config.name,
                created_at=datetime.now(UTC),
            )
        else:
            if config.codename != existing.codename and self._codename_taken_by_other(
                config.codename, project_id
            ):
                raise codename_conflict(config.codename)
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

    def _codename_taken_by_other(self, codename: str, project_id: ProjectId) -> bool:
        """True when a DIFFERENT project already holds ``codename``. Mirrors the
        DuckDB adapter's UNIQUE-column check — the single audit point for
        codename-collision decisions."""
        return any(
            pid != project_id and rec.codename == codename
            for pid, rec in self._projects.items()
        )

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
            # Mirror DuckDB's UNIQUE codename: uniquify a default shared by
            # several blank projects (``untitled-project``) rather than allowing
            # a silent duplicate — the autosave must never fail or diverge.
            record = ProjectRecord(
                id=project_id,
                codename=free_codename(
                    codename,
                    is_taken=lambda c: self._codename_taken_by_other(c, project_id),
                ),
                name=name,
                created_at=datetime.now(UTC),
            )
        else:
            # Mirror the DuckDB contract: a draft save adopts a changed codename
            # only when it's free (codename is a unique identity); otherwise the
            # existing one is kept (the intended codename rides in the draft).
            new_codename = codename
            if codename != existing.codename and self._codename_taken_by_other(
                codename, project_id
            ):
                new_codename = existing.codename
            record = existing.model_copy(
                update={"codename": new_codename, "name": name}
            )
        self._projects[project_id] = record
        self._drafts[project_id] = config
        return record

    def get_draft(self, project_id: ProjectId) -> dict[str, object] | None:
        draft = self._drafts.get(project_id)
        return normalize_draft(draft) if draft is not None else None

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> ConfigSnapshot:
        try:
            return self._snapshots[snapshot_id]
        except KeyError as exc:
            raise UnknownSnapshotError(str(snapshot_id)) from exc

    def list_snapshots(self, project_id: ProjectId) -> list[ConfigSnapshot]:
        # Same explicit ordering as the DuckDB adapter's
        # ``ORDER BY created_at DESC, config_version DESC`` — insertion order
        # alone is not a contract when two snapshots share a timestamp.
        snaps = [self._snapshots[i] for i in self._by_project.get(project_id, [])]
        return sorted(
            snaps, key=lambda s: (s.created_at, s.config_version), reverse=True
        )

    def delete_project(self, project_id: ProjectId) -> None:
        if project_id not in self._projects:
            raise UnknownProjectError(str(project_id))
        del self._projects[project_id]
        self._drafts.pop(project_id, None)
        self._versions.pop(project_id, None)
        for snapshot_id in self._by_project.pop(project_id, []):
            self._snapshots.pop(snapshot_id, None)
        for key in [k for k in self._by_hash if k[0] == project_id]:
            self._by_hash.pop(key, None)


__all__ = ["InMemoryProjectConfigRepository"]
