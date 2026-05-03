"""``StorageManager`` — backend selection + connection lifecycle.

Per ``docs/architecture/03_STORAGE_ABSTRACTION.md`` "Storage manager":
this is the only place that knows whether the project is using the
in-memory backend (M0+, used by tests), DuckDB (M4), or PostgreSQL
(future). Application code receives a backend handle (memory in M0;
``DuckdbBackend`` in M4) and reaches for repository ports through it.

M2 ships only the in-memory backend wiring; the DuckDB connection
lifecycle (load spatial extension, pragma defaults, single-writer
enforcement) lands in M4 alongside ``src/ghsci/storage/duckdb/``.
"""

from __future__ import annotations

from typing import Any

from ghsci.settings.deployment import DeploymentConfig, StorageSettings
from ghsci.storage.memory import MemoryBackend


class StorageManager:
    """Builds the backend handle a process should use.

    Single-process / single-machine in v1. M6 may add a process-pool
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

    @property
    def backend_kind(self) -> str:
        return self._settings.backend

    def open_backend(self) -> Any:
        """Return the backend handle the rest of the app uses.

        M2 ships the in-memory backend regardless of
        ``DeploymentConfig.storage.backend``; M4 wires
        ``src/ghsci/storage/duckdb/DuckdbBackend`` (and selects
        between the two on ``self.backend_kind``).
        """

        return MemoryBackend()
