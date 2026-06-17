"""In-memory ``ProjectLayersManifestRepository``."""

from __future__ import annotations

import copy
from typing import Any

from ghsci.storage.ids import ProjectId


class InMemoryProjectLayersManifestRepository:
    def __init__(self) -> None:
        # One latest manifest per project (last write wins). The DuckDB
        # adapter retains older versions for audit, but the read path only
        # ever needs the most-recently-built one, so memory keeps just that.
        self._latest: dict[ProjectId, dict[str, Any]] = {}

    def put(
        self,
        *,
        project_id: ProjectId,
        version: str,
        manifest_json: dict[str, Any],
    ) -> None:
        # Deep-copy on write so a later caller mutation can't alter the store.
        self._latest[project_id] = copy.deepcopy(manifest_json)

    def get(self, project_id: ProjectId) -> dict[str, Any] | None:
        stored = self._latest.get(project_id)
        return copy.deepcopy(stored) if stored is not None else None

    def delete(self, project_id: ProjectId) -> None:
        self._latest.pop(project_id, None)
