"""``PostgresBackend`` — the server edition's global storage handle.

Nothing here mirrors `DuckdbBackend`'s shape, and the differences are the point:

- No `_GLOBAL_LOCK`. The DuckDB adapter serialises every read as well as every
  write behind a process-global lock, because its spatial extension keeps
  process-global GEOS/GDAL/PROJ state. There is no such thing to protect here,
  and removing the single-writer ceiling is the stated reason this edition exists
  (ADR 0008).
- No per-project connection cache and no `close_project_backend` file-lock
  dance. ADR 0008 D1 puts every project in one shared schema, so a project handle
  owns no exclusive resource — `close_project_backend` exists to satisfy the port
  and has nothing to release.
- No `is_database_invalidated`. That flag reports whether a DuckDB fatal
  corrupted a project file. Postgres has no equivalent failure, so the honest
  answer is a constant `False` rather than a field nothing ever sets.
"""

from __future__ import annotations

from ghsci.storage.ids import ProjectId
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres.incident import PostgresIncidentRepository
from ghsci_server.storage_postgres.project_backend import PostgresProjectBackend
from ghsci_server.storage_postgres.project_config import (
    PostgresProjectConfigRepository,
)
from ghsci_server.storage_postgres.project_layers_manifest import (
    PostgresProjectLayersManifestRepository,
)
from ghsci_server.storage_postgres.run import PostgresRunRepository
from ghsci_server.storage_postgres.task import PostgresTaskRepository


class NotImplementedTier(NotImplementedError):
    """Raised by a port slice the adapter has not reached yet.

    A dedicated type rather than a bare `NotImplementedError` so the contract
    harness can tell "this adapter does not do that yet" apart from a genuine
    bug, and skip precisely. The message names the slice, so a skip reason in a
    test summary is a work item.
    """

    def __init__(self, slice_name: str) -> None:
        super().__init__(
            f"the Postgres adapter does not implement {slice_name} yet "
            "(ghsci_server.storage_postgres)"
        )
        self.slice_name = slice_name


class PostgresBackend:
    """Global handle over one Postgres deployment.

    `schema` names the deployment, not a project — ADR 0008 D1. It exists as a
    parameter so a contract test gets the isolation a per-test DuckDB file gives
    it for free; production passes one stable name.
    """

    def __init__(
        self,
        *,
        dsn: str,
        schema: str = "ghsci",
        min_size: int = 1,
        max_size: int = 10,
        application_name: str = "ghsci",
        idle_in_transaction_timeout_s: int = 300,
        statement_timeout_s: int = 0,
    ) -> None:
        self._connections = PostgresConnections(
            dsn,
            schema,
            min_size=min_size,
            max_size=max_size,
            application_name=application_name,
            idle_in_transaction_timeout_s=idle_in_transaction_timeout_s,
            statement_timeout_s=statement_timeout_s,
        )
        self._connections.open()
        self._connections.bootstrap()

        self.project_config = PostgresProjectConfigRepository(self._connections)
        self.run = PostgresRunRepository(self._connections)
        self.task = PostgresTaskRepository(self._connections)
        self.incident = PostgresIncidentRepository(self._connections)
        self.project_layers_manifest = PostgresProjectLayersManifestRepository(
            self._connections
        )

    def open_project_backend(self, project_id: ProjectId) -> PostgresProjectBackend:
        """A project-scoped view, built fresh each call.

        The DuckDB backend caches these behind a lock because each one owns a
        file handle and a lease, so opening twice would mean two writers on one
        file. Under D1 a handle owns nothing — it is a project_id and some
        repositories over the shared pool — so a cache would add eviction bugs
        and save an object allocation.
        """
        return PostgresProjectBackend(self._connections, project_id)

    def close_project_backend(self, project_id: ProjectId) -> bool:
        """Nothing to release: under D1 a project handle owns no connection and
        no file lock. `False` is the port's "there was nothing cached"."""
        del project_id
        return False

    @property
    def is_database_invalidated(self) -> bool:
        """Always `False`. The flag reports a DuckDB fatal having corrupted a
        project file; Postgres has no equivalent failure to report."""
        return False

    # -- lifecycle ----------------------------------------------------

    def close(self) -> None:
        self._connections.close()

    def drop_schemas(self) -> None:
        """Remove every schema this deployment owns. Test teardown only — there
        is no production path that should ever call it."""
        self._connections.drop()


__all__ = ["NotImplementedTier", "PostgresBackend"]
