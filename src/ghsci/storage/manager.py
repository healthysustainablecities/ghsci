"""``StorageManager`` — backend selection + per-project handle lifecycle.

Per ``docs/architecture/03_STORAGE_ABSTRACTION.md`` and
``02_DATABASE_ARCHITECTURE.md``: the v1 storage surface is split into
two tiers — one global handle and a per-project handle (one DuckDB file
per project) for every ``catalog.*`` / ``curated.*`` / ``serving.*``
table.

``StorageManager`` resolves a backend NAME to a factory through a registry, rather
than hardcoding one implementation. ``duckdb`` is registered here and is the
default; another edition registers its own adapter at startup (ADR 0007). This is
what lets this module name no symbol belonging to another edition — the registry
is the only coupling, and it is a string key.

Registration is explicit, never discovered. An ``entry_points`` scan would find
adapters nobody asked for and turn "which backend am I running" into a question
about the installed environment; the composition root importing an adapter on
purpose is both debuggable and auditable.
"""

from __future__ import annotations

from collections.abc import Callable

from ghsci.settings.deployment import DeploymentConfig, StorageSettings
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend, ProjectBackend
from ghsci.storage.project_import import (
    global_projects_imported,
    import_global_projects,
)
from ghsci.storage.sqlite.auth_store import AuthStore
from ghsci.storage.sqlite.backend import SqliteControlPlane

__all__ = [
    "BackendFactory",
    "StorageManager",
    "register_backend",
    "registered_backends",
]

BackendFactory = Callable[[DeploymentConfig], GlobalBackend]
"""Builds a global-tier handle from deployment config.

The return annotation is load-bearing: assigning a concrete adapter to a
``GlobalBackend``-typed slot is where ``mypy --strict`` verifies it structurally
conforms to the port contract. That check is how an adapter is known to be
complete, so a factory must stay annotated rather than returning ``Any``."""

_BACKEND_FACTORIES: dict[str, BackendFactory] = {}


def register_backend(name: str, factory: BackendFactory) -> None:
    """Register ``name`` as a selectable ``storage.backend``.

    Raises on a duplicate name rather than replacing: two adapters answering to
    one key is a composition mistake, and silently taking the last one would make
    which database you are talking to depend on import order.
    """
    if name in _BACKEND_FACTORIES:
        raise ValueError(f"storage backend {name!r} is already registered")
    _BACKEND_FACTORIES[name] = factory


def registered_backends() -> tuple[str, ...]:
    """Every currently selectable backend name, sorted."""
    return tuple(sorted(_BACKEND_FACTORIES))


def _open_duckdb(deployment: DeploymentConfig) -> GlobalBackend:
    # Imported lazily so that importing this module does not import duckdb — an
    # edition that never selects it should not pay for loading it.
    from ghsci.storage.duckdb import DuckdbBackend

    return DuckdbBackend(deployment)


register_backend("duckdb", _open_duckdb)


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
        if (
            self._settings.backend != "duckdb"
            and self._settings.maintenance_dsn is not None
            and self._settings.maintenance_dsn
            == (self._settings.app_dsn or self._settings.dsn)
        ):
            raise ValueError("Application and maintenance credentials must be distinct")
        self._backend_kind: str = backend_kind or self._settings.backend
        self._global_backend: GlobalBackend | None = None
        self._maintenance_backend: GlobalBackend | None = None
        self._control_plane: SqliteControlPlane | None = None
        self._auth_store: AuthStore | None = None

    @property
    def backend_kind(self) -> str:
        return self._backend_kind

    def open_global_backend(self) -> GlobalBackend:
        """Return the global tier handle (process-singleton).

        The backend name is resolved through the registry. Validation lives here
        rather than in ``StorageSettings`` because only this point knows which
        adapters the running process actually registered — a name valid in one
        edition is not valid in another, and a config-time ``Literal`` could not
        express that without naming another edition's adapter.

        Structural conformance to the port contract is verified by ``mypy
        --strict`` at ``BackendFactory``'s return annotation.
        """

        if self._global_backend is None:
            factory = _BACKEND_FACTORIES.get(self._backend_kind)
            if factory is None:
                raise ValueError(
                    f"unknown storage backend {self._backend_kind!r}; "
                    f"registered: {', '.join(registered_backends()) or '(none)'}. "
                    "An adapter is selectable only once its edition has registered "
                    "it — see docs/adr/0007-two-editions-duckdb-and-postgis.md"
                )
            self._global_backend = factory(self._deployment)
        assert self._global_backend is not None  # assigned just above when None
        return self._global_backend

    def open_maintenance_backend(self) -> GlobalBackend:
        """Explicit dependency for trusted background/admin services.

        Embedded and compatibility owner deployments reuse their sole handle.
        No implicit fallback from a configured restricted pool to owner access.
        """
        if self._backend_kind == "duckdb":
            return self.open_global_backend()
        if self._settings.maintenance_dsn is None:
            if (
                self._settings.app_dsn is not None
                or self._settings.runtime_role != "owner"
            ):
                raise ValueError(
                    "Restricted server deployments require storage.maintenance_dsn"
                )
            return self.open_global_backend()
        if self._maintenance_backend is None:
            storage = self._settings.model_copy(
                update={
                    "dsn": self._settings.maintenance_dsn,
                    "app_dsn": None,
                    "runtime_role": "maintenance",
                    "migrate_on_start": False,
                }
            )
            deployment = self._deployment.model_copy(update={"storage": storage})
            self._maintenance_backend = _BACKEND_FACTORIES[self._backend_kind](
                deployment
            )
        return self._maintenance_backend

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
            plane = SqliteControlPlane.for_deployment(self._deployment)
            try:
                # Marker first: once imported, a CLI tool opening the plane
                # while the API holds global.duckdb must not touch it.
                if not global_projects_imported(plane):
                    import_global_projects(self.open_maintenance_backend(), plane)
            except BaseException:
                plane.close()
                raise
            self._control_plane = plane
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
