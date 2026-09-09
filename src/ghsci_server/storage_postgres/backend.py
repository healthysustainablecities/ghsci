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

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime

from psycopg import sql

from ghsci.performance import TaskPerformanceMetrics
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    ReportRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.incident import (
    FailureEnvelope,
    IncidentRecord,
    IncidentWrite,
)
from ghsci.storage.interfaces.incident import IncidentRepository as _IncidentRepo
from ghsci.storage.interfaces.project_config import (
    ProjectConfigRepository,
    ProjectInUseError,
    UnknownProjectError,
)
from ghsci.storage.interfaces.project_layers_manifest import (
    ProjectLayersManifestRepository,
)
from ghsci.storage.interfaces.run import RunRepository, RunRow, RunStatus
from ghsci.storage.interfaces.task import TaskRepository, TaskRow, TaskStatus
from ghsci.storage.project_lifecycle import ProjectLifecycle
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._partitions import (
    PARTITIONED_TABLES,
    create_project_partitions,
    drop_project_partitions,
)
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

#: Every table carrying ``project_id``, ordered children before parents.
#:
#: Explicit rather than derived from the catalog, and explicit rather than
#: ``ON DELETE CASCADE``: migration 0002 left that decision open because "a
#: wrong cascade deletes data silently", and a list a reviewer can read is the
#: answer to that. The cost of an explicit list is that it can fall behind the
#: schema, so it does not rely on being maintained — a contract test seeds a
#: row in every table carrying ``project_id`` and asserts the delete leaves
#: none, which fails the moment a table is added without being added here.
_PROJECT_TABLES_CHILD_FIRST: tuple[str, ...] = (
    # Leaves: rows nothing else references.
    "scenario_delta",
    "indicator_result",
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
    "incidents",
    # Then the rows those referenced.
    "runs",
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

#: Kept by ``reset_project``: the project's identity and the history that
#: explains why it was reset. Everything else is data and goes.
_IDENTITY_TABLES = frozenset({"project_config_snapshot", "incidents"})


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
        timeout_s: float = 30.0,
        app_dsn: str | None = None,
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
            timeout_s=timeout_s,
            app_dsn=app_dsn,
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
            self.run: RunRepository = PostgresRunRepository(self._connections)
            self.task: TaskRepository = PostgresTaskRepository(self._connections)
            self.incident: _IncidentRepo = PostgresIncidentRepository(self._connections)
            self.project_layers_manifest: ProjectLayersManifestRepository = (
                PostgresProjectLayersManifestRepository(self._connections)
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

    # -- failure persistence ------------------------------------------

    def complete_task_with_incident(
        self,
        task_id: TaskId,
        *,
        failure: FailureEnvelope,
        status: TaskStatus,
        completed_at: datetime,
        ingestion_run_id: IngestionRunId | None = None,
        indicator_result_set_id: IndicatorResultSetId | None = None,
        report_run_id: ReportRunId | None = None,
        error: str | None = None,
        performance_json: TaskPerformanceMetrics | None = None,
    ) -> TaskRow:
        """Incident + terminal task state, in ONE transaction.

        Same composition and the same reason as the baseline: two separate
        calls would let a crash between them leave a `failed` task nobody can
        explain, or an incident whose task still looks in flight. Associations
        and `code_version` are read from the durable rows rather than taken
        from the envelope — one field, one source of truth.
        """
        task = self.task.get(task_id)
        run = self.run.get(task.run_id)
        with self.unit_of_work():
            self.incident.record(
                IncidentWrite.from_envelope(
                    failure,
                    project_id=str(run.project_id),
                    code_version=run.code_version,
                    run_id=str(task.run_id),
                    task_id=str(task_id),
                )
            )
            return self.task.complete_task(
                task_id,
                status=status,
                completed_at=completed_at,
                ingestion_run_id=ingestion_run_id,
                indicator_result_set_id=indicator_result_set_id,
                report_run_id=report_run_id,
                error=error,
                performance_json=performance_json,
            )

    def complete_run_with_incident(
        self,
        run_id: RunId,
        *,
        failure: FailureEnvelope,
        status: RunStatus,
        completed_at: datetime,
        error: str,
    ) -> RunRow:
        """Run-scoped equivalent, for a failure with no task to attach to."""
        run = self.run.get(run_id)
        with self.unit_of_work():
            self.incident.record(
                IncidentWrite.from_envelope(
                    failure,
                    project_id=str(run.project_id),
                    code_version=run.code_version,
                    run_id=str(run_id),
                )
            )
            return self.run.complete_run(
                run_id, status=status, completed_at=completed_at, error=error
            )

    def record_project_incident(
        self,
        project_id: ProjectId,
        *,
        failure: FailureEnvelope,
        code_version: str,
    ) -> IncidentRecord:
        """A failure that never got as far as opening a run row, so
        `code_version` is passed rather than read back from one."""
        return self.incident.record(
            IncidentWrite.from_envelope(
                failure, project_id=str(project_id), code_version=code_version
            )
        )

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
        or quietly cascading. `test_project_delete_removes_every_project_row`
        holds that line by seeding a row in every one of them.

        One transaction, where the baseline needs two: it splits because
        DuckDB v1.x rejects a parent DELETE whose children went in the same
        transaction, and Postgres checks the constraint against the
        transaction's own view.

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
        from ghsci_server.storage_postgres._partitions import (
            drop_all_project_partitions,
        )

        self.close_all_project_backends()
        with self.unit_of_work(), self._connections.connection() as conn:
            drop_all_project_partitions(conn)
            conn.execute(
                sql.SQL("TRUNCATE {} CASCADE").format(
                    sql.SQL(", ").join(
                        sql.Identifier(table)
                        for table in (*_PROJECT_TABLES_CHILD_FIRST, "projects")
                    )
                )
            )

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
        """Refuse on evidence of a live launcher, then yield.

        The baseline's claim is a `flock` on the project database file. Under
        D1 there is no file, so the evidence is the same witness
        `reconcile_orphaned` consults in reverse: a non-terminal run whose
        launcher's advisory lock is still granted in `pg_locks` means a live
        process may write project rows, and the deletion parks (`blocked`)
        instead of racing it.
        """
        # ponytail: check-then-yield, no lock held for the block. The delete
        # transaction + FKs arbitrate any race; a per-project advisory lock is
        # the upgrade if one is ever observed.
        with self._connections.connection() as conn:
            cur = conn.execute(
                "SELECT id FROM runs WHERE project_id = %s "
                "AND status IN ('pending', 'running') "
                "AND launcher_lock_key IS NOT NULL AND EXISTS ("
                "  SELECT 1 FROM pg_locks l WHERE l.locktype = 'advisory' "
                "  AND l.granted AND l.objsubid = 1 "
                "  AND l.classid = ((launcher_lock_key >> 32) & x'FFFFFFFF'::bigint)::oid "
                "  AND l.objid = (launcher_lock_key & x'FFFFFFFF'::bigint)::oid) "
                "LIMIT 1",
                (project_id,),
            )
            row = cur.fetchone()
        if row is not None:
            raise ProjectInUseError(
                str(project_id), reason=f"run {row[0]} has a live launcher"
            )
        yield

    def compact_project_storage(self, project_id: ProjectId) -> tuple[int, int]:
        """Postgres reclaims dead tuples through autovacuum; there is no
        per-project file to rewrite. (0, 0) = nothing to do, by contract."""
        return (0, 0)

    def delete_project_records_if_present(self, project_id: ProjectId) -> bool:
        """Every global-tier row for the project; absent rows are success.

        One transaction where the baseline needs two (Postgres checks FKs
        against the transaction's own view), so a crash leaves either
        everything or nothing of this stage.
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
        with self._connections.connection() as conn:
            cur = conn.execute(
                "SELECT count(*) FROM runs WHERE project_id = %s", (project_id,)
            )
            row = cur.fetchone()
        if row is not None and int(row[0]):
            remaining.append(f"{int(row[0])} runs")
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
        """The ordered deletes the lifecycle methods share.

        `tasks` is first and is keyed through `runs` rather than `project_id`,
        because it does not carry one — it is reached by its run. Returns
        whether the authoritative row existed (meaningful under `if_present`).
        """
        # `task.delete_for_project` and `project_config.delete_project*` check
        # out their own connections; only the unit-of-work context variable
        # makes those the SAME connection as `conn` below. Every caller wraps
        # one — this makes the requirement explicit instead of conventional.
        assert self._connections.in_unit_of_work, (
            "_delete_project_rows must run inside unit_of_work()"
        )
        with self._connections.connection() as conn:
            self.task.delete_for_project(project_id)
            # The five partitioned tables go as a catalog operation (0011):
            # `DROP TABLE` on this project's partitions, instead of visiting
            # every row, checking every foreign key and maintaining fourteen
            # indexes. That path was measured at 78.5 s for one project's
            # features alone.
            drop_project_partitions(conn, project_id)
            for table in _PROJECT_TABLES_CHILD_FIRST:
                if keep_identity and table in _IDENTITY_TABLES:
                    continue
                if table in PARTITIONED_TABLES:
                    # Its rows left with the partition. The DELETE would be a
                    # no-op against the DEFAULT partition, and issuing it would
                    # only re-teach the planner a scan we just made unnecessary.
                    continue
                conn.execute(
                    sql.SQL("DELETE FROM {} WHERE project_id = %s").format(
                        sql.Identifier(table)
                    ),
                    (project_id,),
                )
            if keep_identity:
                # A reset keeps the project, so it keeps its partitions: the
                # next apply must have somewhere to write, and a row that
                # reached the DEFAULT partition first would make them
                # un-creatable.
                create_project_partitions(conn, project_id)
        if keep_identity:
            return True
        if if_present:
            return self.project_config.delete_project_if_present(project_id)
        self.project_config.delete_project(project_id)
        return True

    # -- lifecycle ----------------------------------------------------

    def close(self) -> None:
        self._connections.close()

    def drop_schemas(self) -> None:
        """Remove every schema this deployment owns. Test teardown only — there
        is no production path that should ever call it."""
        self._connections.drop()


__all__ = ["PostgresBackend"]
