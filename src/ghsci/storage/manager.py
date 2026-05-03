"""``StorageManager`` — backend selection + per-project handle lifecycle.

Per ``docs/architecture/03_STORAGE_ABSTRACTION.md`` and
``02_DATABASE_ARCHITECTURE.md``: the v1 storage surface is split into
two tiers — one global handle for ``projects`` /
``project_config_snapshot`` / ``runs`` / ``tasks``, and a per-project
handle (one DuckDB file per project) for every ``catalog.*`` /
``curated.*`` / ``serving.*`` table. The storage manager is the only
place that knows whether the project is using the in-memory backend
(M0+, used by tests), DuckDB (M4), or PostgreSQL (future).

M2 ships only the in-memory backend wiring; the DuckDB connection
lifecycle (load spatial extension, pragma defaults, single-writer
enforcement, one connection cache per project_id) lands in M4
alongside ``src/ghsci/storage/duckdb/``.
"""

from __future__ import annotations

from ghsci.settings.deployment import DeploymentConfig, StorageSettings
from ghsci.storage.ids import ProjectId
from ghsci.storage.memory import MemoryBackend, MemoryProjectBackend

__all__ = ["StorageManager"]


class StorageManager:
    """Builds backend handles for global + per-project tiers.

    Single-process / single-machine in v1. M6 may add a process-pool-
    aware variant when the orchestrator's worker pool comes online.
    """

    def __init__(
        self,
        *,
        deployment: DeploymentConfig | None = None,
    ) -> None:
        self._settings: StorageSettings = (
            deployment.storage if deployment is not None else StorageSettings()
        )
        self._global_backend: MemoryBackend | None = None

    @property
    def backend_kind(self) -> str:
        return self._settings.backend

    def open_global_backend(self) -> MemoryBackend:
        """Return the global tier handle (process-singleton).

        Owns the ``projects`` / ``project_config_snapshot`` / runs /
        tasks tables. Only one global backend exists per process.
        """

        if self._global_backend is None:
            self._global_backend = MemoryBackend()
        return self._global_backend

    def open_project_backend(self, project_id: ProjectId) -> MemoryProjectBackend:
        """Return a per-project handle scoped to ``project_id``.

        M2 returns a fresh ``MemoryProjectBackend`` per call (in-memory
        bookkeeping is process-global; the project_id parameter is
        bookkeeping for future-DuckDB use). M4 caches one handle per
        ``project_id`` keyed to the project's DuckDB file and enforces
        single-writer semantics.
        """

        return self.open_global_backend().open_project_backend(project_id)
