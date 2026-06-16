"""``ProjectLayersManifestRepository`` — materialized Explore-map manifest.

Owns the global-tier ``project_layers_manifest`` table (migration
``0004``): a serving cache of the Explore layers manifest, keyed by
``(project_id, version)`` where ``version`` is the build's
``config_hash``. Lets ``GET …/layers`` serve the manifest from the
GLOBAL DB without opening the per-project DuckDB — which is blocked
whenever any run (apply or indicator/report) holds the per-project
single-writer lock. See ``api/routes/layers.py`` for the read path and
migration ``0004_project_layers_manifest.sql`` for the rationale.
"""

from __future__ import annotations

from typing import Any, Protocol

from ghsci.storage.ids import ProjectId


class ProjectLayersManifestRepository(Protocol):
    """Lifecycle for the global ``project_layers_manifest`` table."""

    def put(
        self,
        *,
        project_id: ProjectId,
        version: str,
        manifest_json: dict[str, Any],
    ) -> None:
        """Insert or replace the materialized manifest for
        ``(project_id, version)``. ``manifest_json`` is the full
        JSON-serialized ``LayersManifestResponse`` and must carry the
        same ``version`` so the read path can match it to the current
        build. Idempotent for a given ``(project_id, version)``."""
        ...

    def get(self, project_id: ProjectId) -> dict[str, Any] | None:
        """Return the most recently built manifest_json for the project
        (the row with the latest ``built_at``), or ``None`` when the
        project has no materialized manifest yet. The caller compares
        ``manifest["version"]`` against the current build hash before
        serving it."""
        ...

    def delete(self, project_id: ProjectId) -> None:
        """Delete EVERY materialized manifest row for the project (all build
        versions). Called by the teardown paths (``delete_project`` /
        ``reset_project``) so a wiped project leaves no orphaned manifest in the
        global DB. Idempotent — a no-op when the project has no manifest."""
        ...
