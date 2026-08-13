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
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.storage.sqlite.backend import SqliteControlPlane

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
        self._control_plane: SqliteControlPlane | None = None
        self._auth_store: AuthStore | None = None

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

    def open_control_plane(self) -> SqliteControlPlane:
        """Return the SQLite control-plane handle (process-singleton).

        Separate from :meth:`open_global_backend` on purpose, and only for as
        long as both exist. ``GlobalBackend`` still declares ``run`` and
        ``task``, whose tables the workflow model supersedes with ``phase_runs``
        and ``task_runs`` — so the control plane cannot satisfy that protocol,
        and making it pretend to would mean writing the very compatibility shim
        the clean start exists to avoid (ADR 0003 D4).

        Two accessors is the honest shape while the executor migrates: code that
        has moved to the workflow model asks for this one, code that has not
        keeps asking for the other, and the day the second has no callers left
        is the day it is deleted rather than quietly re-implemented.
        """

        if self._control_plane is None:
            self._control_plane = SqliteControlPlane.for_deployment(self._deployment)
        return self._control_plane

    def close_control_plane(self) -> None:
        """Release the control-plane connection, checkpointing its WAL."""

        if self._control_plane is not None:
            self._control_plane.close()
            self._control_plane = None

    def open_auth_store(self) -> AuthStore:
        """Return the identity-store handle (process-singleton).

        A third accessor beside the global backend and the control plane —
        deliberately its own file and its own pool (21_MULTI_USER.md §3 D1,
        §4.2): identity survives resets by construction and session reads
        never queue behind workflow transactions.
        """

        if self._auth_store is None:
            self._auth_store = AuthStore.for_deployment(self._deployment)
        return self._auth_store

    def close_auth_store(self) -> None:
        """Drain and close the identity pool (lifespan shutdown)."""

        if self._auth_store is not None:
            self._auth_store.close()
            self._auth_store = None

    def open_project_backend(self, project_id: ProjectId) -> ProjectBackend:
        """Return a per-project handle scoped to ``project_id``.

        DuckDB caches one handle per ``project_id`` (single-writer-per-
        file), so repeated opens of the same project return the same
        backend instance.
        """

        return self.open_global_backend().open_project_backend(project_id)
