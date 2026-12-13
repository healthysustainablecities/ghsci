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

import json
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager

from psycopg.errors import NoDataFound

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.project_anchor import ProjectAnchor
from ghsci.storage.interfaces.project_config import (
    EXPORT_PROJECT_COLUMNS,
    ConfigSnapshot,
    ProjectConfigRepository,
    ProjectExport,
    UnknownProjectError,
    project_export,
)
from ghsci.storage.interfaces.project_layers_manifest import (
    ProjectLayersManifestRepository,
)
from ghsci.storage.project_lifecycle import ProjectLifecycle
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor
from ghsci_server.storage_postgres.project_anchor import PostgresProjectAnchor
from ghsci_server.storage_postgres.project_backend import PostgresProjectBackend
from ghsci_server.storage_postgres.project_config import (
    PostgresProjectConfigRepository,
)
from ghsci_server.storage_postgres.project_layers_manifest import (
    PostgresProjectLayersManifestRepository,
)

#: Every table carrying ``project_id``, ordered children before parents.
#:
#: Explicit rather than derived from the catalog, and explicit rather than
#: ``ON DELETE CASCADE``: migration 0002 left that decision open because "a
#: wrong cascade deletes data silently", and a list a reviewer can read is the
#: answer to that. The cost of an explicit list is that it can fall behind the
#: schema, so it does not rely on being maintained — an integration test seeds a
#: row in every table carrying ``project_id`` and asserts the delete leaves
#: none, which fails the moment a table is added without being added here.
_PROJECT_TABLES_CHILD_FIRST: tuple[str, ...] = (
    # Leaves: rows nothing else references.
    "scenario_delta",
    "indicator_result",
    "grid_cell_block",
    "grid_block",
    "indicator_result_generation_member",
    "indicator_result_publication",
    "observation_lineage",
    "observation",
    "feature_relationship",
    "ingestion_quarantine",
    "loader_output_manifest",
    "input_generation",
    "phase_output_marker",
    "project_layers_manifest",
    "report_run",
    # Then the rows those referenced.
    "indicator_result_generation",
    "indicator_result_set",
    "file_asset",
    "ingestion_run",
    "scenario",
    "feature",
    "feature_type",
    "data_source",
    "project_config_snapshot",
)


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
        tile_statement_timeout_s: float = 0.0,
        timeout_s: float = 30.0,
        app_dsn: str | None = None,
        migrate_on_start: bool = True,
        runtime_role: str | None = None,
        deployment: DeploymentConfig | None = None,
    ) -> None:
        self._connections = PostgresConnections(
            dsn,
            schema,
            min_size=min_size,
            max_size=max_size,
            application_name=application_name,
            idle_in_transaction_timeout_s=idle_in_transaction_timeout_s,
            statement_timeout_s=statement_timeout_s,
            tile_statement_timeout_s=tile_statement_timeout_s,
            timeout_s=timeout_s,
            app_dsn=app_dsn,
            migrate_on_start=migrate_on_start,
            runtime_role=runtime_role,
        )
        # open() bootstraps on a direct connection BEFORE the pool exists, so
        # a migration failure leaks nothing and the first pooled connection is
        # born with the enum loaders configured.
        self._connections.open()
        # From here the object owns an open pool and a liveness connection;
        # any construction failure must close them (a crash-looping startup
        # otherwise leaks max_size + 1 server connections per attempt).
        try:
            # A project's artifacts live on the filesystem whichever engine
            # holds its rows, so this is the same neutral helper the baseline
            # uses. It needs the deployment for the paths; a handle built
            # without one (the contract fixtures) deletes rows only — which is
            # all there is to delete when nothing has written an artifact.
            self.project_lifecycle = (
                ProjectLifecycle(deployment) if deployment is not None else None
            )
            self.project_config: ProjectConfigRepository = (
                PostgresProjectConfigRepository(self._connections)
            )
            self.project_layers_manifest: ProjectLayersManifestRepository = (
                PostgresProjectLayersManifestRepository(self._connections)
            )
            self.project_anchor: ProjectAnchor = PostgresProjectAnchor(
                self._connections
            )
        except BaseException:
            self._connections.close()
            raise

    def open_project_backend(self, project_id: ProjectId) -> ProjectBackend:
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

    # -- global unit of work ------------------------------------------

    def unit_of_work(self) -> AbstractContextManager[None]:
        """Application-level Unit of Work over the deployment's schemas.

        The DuckDB backend has to name a *connection* here because its global
        tier is a separate file. Under ADR 0008 D1 both tiers live in one
        database behind one pool, so the same primitive the project tier uses
        is the right one — and being reentrant (psycopg nests as SAVEPOINT) it
        composes with the project-tier blocks that may open inside it.
        """
        return self._connections.unit_of_work()

    # -- project lifecycle --------------------------------------------

    def delete_project(self, project_id: ProjectId) -> None:
        """Delete a project's rows across both tiers, plus its artifacts.

        The DuckDB backend deletes a FILE. Under D1 there is no file, so this
        is row deletion across every table carrying `project_id` — done as
        explicit ordered DELETEs rather than `ON DELETE CASCADE`, which is the
        decision migration 0002 deliberately left open ("a wrong cascade
        deletes data silently"). Explicit means every table is named in code
        where a reviewer can see it, and a table added later without being
        added here fails loudly on its foreign key instead of quietly leaking
        or quietly cascading. `test_delete_project_removes_every_project_row`
        holds that line by seeding a row in every one of them.

        One transaction, so a crash leaves either everything or nothing.

        No file-lock claim, because there is no file to claim. The refusal the
        baseline derives from `flock` evidence has no Postgres equivalent; the
        API layer's own busy check is what guards this path.
        """
        self.project_config.get_project(project_id)  # → UnknownProjectError
        with self.unit_of_work():
            self._delete_project_rows(project_id)
        if self.project_lifecycle is not None:
            self.project_lifecycle.remove_all(project_id)

    def reset_project(self, project_id: ProjectId) -> None:
        """Wipe a project's DATA, keep its identity.

        Everything `delete_project` removes except the `projects` row, its
        config snapshots, and its incidents — so a later apply re-ingests from
        scratch against the same project. Artifacts go except `runs/`, which
        the surviving incident rows point at by URI.
        """
        self.project_config.get_project(project_id)  # → UnknownProjectError
        with self.unit_of_work():
            self._delete_project_rows(project_id, keep_identity=True)
        if self.project_lifecycle is not None:
            self.project_lifecycle.remove_data_keeping_diagnostics(project_id)

    def export_projects(self) -> list[ProjectExport]:
        """Read through the maintenance login: the restricted application role
        is under row-level security and would see one principal's projects."""
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "SELECT id, project_id, config_version, config_hash, config_json, "
                "resolved_sources_json, source, code_version, created_by, "
                "created_at FROM project_config_snapshot ORDER BY config_version"
            )
            snapshots: dict[str, list[ConfigSnapshot]] = {}
            for row in cur.fetchall():
                # JSONB comes back parsed; the port carries JSON text.
                snapshot = ConfigSnapshot(
                    **{
                        **row,
                        "config_json": json.dumps(row["config_json"]),
                        "resolved_sources_json": json.dumps(
                            row["resolved_sources_json"]
                        ),
                    }
                )
                snapshots.setdefault(str(snapshot.project_id), []).append(snapshot)
            cur.execute(
                f"SELECT {EXPORT_PROJECT_COLUMNS} FROM projects ORDER BY id"  # noqa: S608 - constant
            )
            return [
                project_export(row, snapshots.get(str(row["id"]), []))
                for row in cur.fetchall()
            ]

    def purge_global_state(self) -> None:
        """Delete every application row, preserving schema and `_migration`.

        Whole tables rather than a per-project loop, for the reason the
        baseline gives: a loop reaches only rows still reachable from
        `projects`, and misses the crash-orphaned ones — which are exactly what
        a factory reset exists to clear.

        Catalog operations, not row deletes. A reset of four cities spent six
        minutes in ``DELETE FROM feature`` — 1.25M rows, each paying a
        foreign-key check per referencing table — while the UI reported the
        request as failed. Every project partition is dropped straight from the
        catalog (a partition whose project row is already gone is exactly the
        residue a reset exists to clear), and the parents with their default
        partitions are truncated in one statement; ``CASCADE`` reaches any
        referencing table not named here.
        """
        self.close_all_project_backends()
        with self.unit_of_work(), self._connections.connection() as conn:
            conn.execute("SELECT purge_project_data()")

    def delete_indicator_results(self, project_id: ProjectId) -> int:
        """Every indicator result for one project; features and config kept."""
        self.project_config.get_project(project_id)  # → UnknownProjectError
        return int(self.open_project_backend(project_id).indicator_result.delete_all())

    def delete_all_indicator_results(self) -> int:
        """The same, across every project. Idempotent.

        No "was the database ever materialized" skip: the baseline needs one so
        it does not create an empty DuckDB file per project, and D1 has no
        per-project file to create.
        """
        return sum(
            int(self.open_project_backend(record.id).indicator_result.delete_all())
            for record in self.project_config.list_projects()
        )

    def close_all_project_backends(self) -> None:
        """Nothing to close. `open_project_backend` builds a fresh handle that
        owns no connection and no file, so there is no cache to evict — the
        same reason `close_project_backend` has nothing to release."""

    # --- Resumable deletion primitives -------------------------------
    #
    # The same split the baseline documents: `delete_project` above is one
    # existence-checked orchestration, unusable as a resumable stage because a
    # retry after the authoritative row is gone raises `UnknownProjectError`.
    # These pieces each treat an absent target as done.

    @contextmanager
    def exclusive_project_files(self, project_id: ProjectId) -> Iterator[None]:
        """Nothing to claim: under D1 there is no project file. What says a
        project is busy on this edition is the control plane — the deletion
        service refuses while it holds a non-terminal workflow for the project.
        """
        del project_id
        yield

    def compact_project_storage(self, project_id: ProjectId) -> tuple[int, int]:
        """Postgres reclaims dead tuples through autovacuum; there is no
        per-project file to rewrite. (0, 0) = nothing to do, by contract."""
        return (0, 0)

    def delete_project_records_if_present(self, project_id: ProjectId) -> bool:
        """Every global-tier row for the project; absent rows are success.

        One transaction, so a crash leaves either everything or nothing of
        this stage.
        """
        with self.unit_of_work():
            return self._delete_project_rows(project_id, if_present=True)

    def remove_project_storage_if_present(self, project_id: ProjectId) -> None:
        """Project directory contents and artifacts, keeping lease sidecars.

        `project_lifecycle` is None only for deployment-less handles (tests
        constructing `PostgresBackend(dsn=...)` directly); then there is no
        directory to remove and this is the idempotent no-op the stage allows.
        """
        if self.project_lifecycle is not None:
            self.project_lifecycle.remove_all(project_id)

    def remove_project_directory_if_present(self, project_id: ProjectId) -> None:
        """Drop the now lock-only directory, after the claim is released."""
        if self.project_lifecycle is not None:
            self.project_lifecycle.remove_project_dir(project_id)

    def verify_project_absent(self, project_id: ProjectId) -> list[str]:
        """What, if anything, this tier still holds for the project."""
        remaining: list[str] = []
        try:
            self.project_config.get_project(project_id)
        except UnknownProjectError:
            pass
        else:
            remaining.append("projects row")
        if self.project_lifecycle is not None:
            if self.project_lifecycle.project_dir(project_id).exists():
                remaining.append("project directory")
            if self.project_lifecycle.artifacts_dir(project_id).exists():
                remaining.append("artifacts directory")
        return remaining

    def _delete_project_rows(
        self,
        project_id: ProjectId,
        *,
        keep_identity: bool = False,
        if_present: bool = False,
    ) -> bool:
        """The ordered deletes the lifecycle methods share. Returns whether
        the authoritative row existed (meaningful under `if_present`).
        """
        # The narrow database operation owns DDL and fixed-table deletes; the
        # adapter's unit of work preserves rollback with surrounding work.
        assert self._connections.in_unit_of_work, (
            "_delete_project_rows must run inside unit_of_work()"
        )
        with self._connections.connection() as conn:
            try:
                row = conn.execute(
                    "SELECT delete_project_data(%s, %s, %s)",
                    (project_id, keep_identity, if_present),
                ).fetchone()
            except NoDataFound as exc:
                raise UnknownProjectError(str(project_id)) from exc
        assert row is not None
        return bool(row[0])

    # -- lifecycle ----------------------------------------------------

    def close(self) -> None:
        self._connections.close()

    def drop_schemas(self) -> None:
        """Remove every schema this deployment owns. Test teardown only — there
        is no production path that should ever call it."""
        self._connections.drop()


__all__ = ["PostgresBackend"]
