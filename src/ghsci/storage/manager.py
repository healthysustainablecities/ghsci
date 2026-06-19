"""``StorageManager`` — backend selection + per-project handle lifecycle.

Per ``docs/architecture/03_STORAGE_ABSTRACTION.md`` and
``02_DATABASE_ARCHITECTURE.md``: the v1 storage surface is split into
two tiers — one global handle and a per-project handle (one DuckDB file
per project) for every ``catalog.*`` / ``curated.*`` / ``serving.*``
table.

``StorageManager`` builds the ``DuckdbBackend`` — the single v1 persistence
implementation (see ``docs/adr/0001-eliminate-in-memory-storage-adapter.md``).
"""

from __future__ import annotations

from ghsci.settings.deployment import DeploymentConfig, StorageSettings
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend, ProjectBackend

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
        backend_kind: str | None = None,
    ) -> None:
        self._deployment: DeploymentConfig = deployment or DeploymentConfig()
        self._settings: StorageSettings = self._deployment.storage
        self._backend_kind: str = backend_kind or self._settings.backend
        self._global_backend: GlobalBackend | None = None

    @property
    def backend_kind(self) -> str:
        return self._backend_kind

    def open_global_backend(self) -> GlobalBackend:
        """Return the global tier handle (process-singleton).

        The assignment of a concrete ``DuckdbBackend`` to a ``GlobalBackend``-typed
        slot is where ``mypy --strict`` verifies the backend structurally conforms
        to the port contract.
        """

        if self._global_backend is None:
            if self._backend_kind != "duckdb":
                raise ValueError(
                    f"unsupported storage backend {self._backend_kind!r}; v1 is "
                    "DuckDB-only (see docs/adr/"
                    "0001-eliminate-in-memory-storage-adapter.md)"
                )
            from ghsci.storage.duckdb import DuckdbBackend

            self._global_backend = DuckdbBackend(self._deployment)
        assert self._global_backend is not None  # assigned just above when None
        return self._global_backend

    def open_project_backend(self, project_id: ProjectId) -> ProjectBackend:
        """Return a per-project handle scoped to ``project_id``.

        DuckDB caches one handle per ``project_id`` (single-writer-per-
        file). The in-memory backend yields a fresh placeholder per
        call (process-global bookkeeping; no real concurrency to guard).
        """

        return self.open_global_backend().open_project_backend(project_id)
