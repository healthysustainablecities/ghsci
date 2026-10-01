"""DuckDB backend handles for the global + per-project tiers.

Per ``docs/architecture/02_DATABASE_ARCHITECTURE.md``:

- One global DuckDB file (``data/global.duckdb`` by default) holds
  ``projects``, ``project_config_snapshot``, ``runs``, ``tasks``.
- One DuckDB file per project (``data/projects/<project_id>/project.duckdb``)
  holds every ``catalog.*`` / ``curated.*`` / ``serving.*`` table.

Backends apply migrations on construction so the schema is ready
before the first repository call. Per-project backends are cached
per ``project_id`` to enforce DuckDB's single-writer semantics.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import duckdb

from ghsci.performance import TaskPerformanceMetrics
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.duckdb.connection import (
    open_connection,
    open_project_connection,
    preinstall_spatial,
)
from ghsci.storage.duckdb.incident import DuckdbIncidentRepository
from ghsci.storage.duckdb.migrations import MigrationRunner
from ghsci.storage.duckdb.project_config import DuckdbProjectConfigRepository
from ghsci.storage.duckdb.project_layers_manifest import (
    DuckdbProjectLayersManifestRepository,
)
from ghsci.storage.duckdb.run import DuckdbRunRepository
from ghsci.storage.duckdb.task import DuckdbTaskRepository
from ghsci.storage.duckdb.threadsafe import ThreadSafeConnection
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    ReportRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.incident import (
    FailureEnvelope,
    IncidentRecord,
    IncidentWrite,
)
from ghsci.storage.interfaces.project_config import (
    ProjectInUseError,
    UnknownProjectError,
)
from ghsci.storage.lifecycle_lock import LifecycleLock
from ghsci.storage.project_lease import (
    ProjectDbBusy,
    ProjectDbHandoff,
    ProjectDbLease,
)
from ghsci.storage.project_lifecycle import ProjectLifecycle

if TYPE_CHECKING:
    # Port Protocols typed onto the composed-backend attributes below so
    # ``mypy --strict`` verifies (a) each adapter structurally conforms to its
    # port and (b) every ``self.<port>.method(...)`` call site. Imported under
    # TYPE_CHECKING because the concrete adapters are imported lazily inside
    # ``__init__`` to break an import cycle; the Protocols carry no such cycle
    # (no ``interfaces/`` module imports ``storage.duckdb``).
    from ghsci.storage.interfaces import (
        FeatureRelationshipRepository,
        FeatureRepository,
        FeatureTypeRepository,
        FileAssetRepository,
        IndicatorCatalogRepository,
        IndicatorResultRepository,
        IngestionQuarantineRepository,
        IngestionRunRepository,
        ObservationRepository,
        ProjectConfigRepository,
        ProjectLayersManifestRepository,
        ReportCatalogRepository,
        ReportRunRepository,
        ScenarioRepository,
        ServingRepository,
        SourceCatalogRepository,
    )
    from ghsci.storage.interfaces.incident import IncidentRepository
    from ghsci.storage.interfaces.phase_output_marker import (
        PhaseOutputMarkerRepository,
    )
    from ghsci.storage.interfaces.run import RunRepository, RunRow, RunStatus
    from ghsci.storage.interfaces.task import TaskRepository, TaskRow, TaskStatus

# Migrations ship as package data (per pyproject's
# tool.setuptools.package-data). Resolve via importlib.resources so the
# path is correct in both editable installs and wheel installs.
_PACKAGE_ROOT = resources.files("ghsci")
_GLOBAL_MIGRATIONS = Path(str(_PACKAGE_ROOT / "migrations" / "v1" / "global"))
_PROJECT_MIGRATIONS = Path(str(_PACKAGE_ROOT / "migrations" / "v1" / "project"))

_log = logging.getLogger("ghsci.storage.duckdb.backend")


def _resolve_global_path(deployment: DeploymentConfig) -> Path:
    return Path(deployment.storage.global_db_path)


def _resolve_project_path(deployment: DeploymentConfig, project_id: ProjectId) -> Path:
    return Path(deployment.storage.project_db_dir) / str(project_id) / "project.duckdb"


_PROJECT_PORT_NAMES: tuple[str, ...] = (
    "source_catalog",
    "ingestion_run",
    "ingestion_quarantine",
    "file_asset",
    "feature_type",
    "feature",
    "feature_relationship",
    "observation",
    "indicator_catalog",
    "indicator_result",
    "report_catalog",
    "report_run",
    "serving",
    "scenario",
    "phase_output_marker",
    "loader_manifest",
)


def _refuse_two_current_cells_per_key(con: Any) -> None:
    """At most one current grid cell per ``cell_key`` (the Postgres edition
    enforces it with an index, migration 0016; this schema allows none). A
    second current copy of the same lattice would count the same people twice
    in every aggregate."""
    duplicate = con.execute(
        "SELECT json_extract_string(attributes_json, '$.cell_key') AS cell_key "
        "FROM curated.feature WHERE is_current AND type_slug = 'grid_cell' "
        "AND json_extract_string(attributes_json, '$.cell_key') IS NOT NULL "
        "GROUP BY 1 HAVING count(*) > 1 LIMIT 1"
    ).fetchone()
    if duplicate is not None:
        from ghsci.storage.errors import PreconditionFailedError

        raise PreconditionFailedError(
            "two current grid cells share a cell_key: a second current copy of "
            "the same lattice would count the same people twice",
            context={"cell_key": duplicate[0]},
        )


class DuckdbProjectBackend:
    """Per-project DuckDB handle.

    All 15 per-project ports ship real DuckDB adapters as of M4 slice 7.
    Each port is wired explicitly so a Protocol drift between this
    surface and ``ghsci.storage.interfaces`` fails the contract tests.
    """

    @classmethod
    def port_names(cls) -> tuple[str, ...]:
        """v1 per-project port inventory."""
        return _PROJECT_PORT_NAMES

    @property
    def is_database_invalidated(self) -> bool:
        """Whether a DuckDB fatal has invalidated this project's database.

        Exposed as a port so domain code (the loader runner's failure
        bookkeeping) can ask without reaching for a raw connection. Answering
        must never itself touch DuckDB or raise: callers ask this *while
        handling* the original failure, so a question that could throw would
        replace the very error being reported.
        """
        return bool(getattr(self._con, "is_invalidated", False))

    def interrupt_running_statements(self) -> None:
        self._con.interrupt()

    def __init__(
        self,
        project_id: ProjectId,
        connection: duckdb.DuckDBPyConnection,
        lease: ProjectDbLease | None = None,
    ) -> None:
        self.project_id: ProjectId = project_id
        self._con: duckdb.DuckDBPyConnection = connection
        # The ownership claim this connection was opened under, travelling with it
        # so the two can only be given up together (see ``close``). ``None`` for
        # handles built directly in tests, which own no file to hand over.
        self._lease: ProjectDbLease | None = lease
        from ghsci.storage.duckdb.feature import DuckdbFeatureRepository
        from ghsci.storage.duckdb.feature_relationship import (
            DuckdbFeatureRelationshipRepository,
        )
        from ghsci.storage.duckdb.feature_type import DuckdbFeatureTypeRepository
        from ghsci.storage.duckdb.file_asset import DuckdbFileAssetRepository
        from ghsci.storage.duckdb.indicator_catalog import (
            DuckdbIndicatorCatalogRepository,
        )
        from ghsci.storage.duckdb.indicator_result import (
            DuckdbIndicatorResultRepository,
        )
        from ghsci.storage.duckdb.ingestion_quarantine import (
            DuckdbIngestionQuarantineRepository,
        )
        from ghsci.storage.duckdb.ingestion_run import DuckdbIngestionRunRepository
        from ghsci.storage.duckdb.loader_manifest import (
            DuckdbLoaderManifestRepository,
        )
        from ghsci.storage.duckdb.observation import DuckdbObservationRepository
        from ghsci.storage.duckdb.phase_output_marker import (
            DuckdbPhaseOutputMarkerRepository,
        )
        from ghsci.storage.duckdb.report import (
            DuckdbReportCatalogRepository,
            DuckdbReportRunRepository,
        )
        from ghsci.storage.duckdb.scenario import DuckdbScenarioRepository
        from ghsci.storage.duckdb.serving import DuckdbServingRepository
        from ghsci.storage.duckdb.source_catalog import DuckdbSourceCatalogRepository

        self.source_catalog: SourceCatalogRepository = DuckdbSourceCatalogRepository(
            connection
        )
        self.ingestion_run: IngestionRunRepository = DuckdbIngestionRunRepository(
            connection
        )
        self.ingestion_quarantine: IngestionQuarantineRepository = (
            DuckdbIngestionQuarantineRepository(connection)
        )
        self.file_asset: FileAssetRepository = DuckdbFileAssetRepository(connection)
        self.feature_type: FeatureTypeRepository = DuckdbFeatureTypeRepository(
            connection
        )
        self.scenario: ScenarioRepository = DuckdbScenarioRepository(
            connection
        )  # The project side of cross-database publication (ADR 0003 D12).
        self.phase_output_marker: PhaseOutputMarkerRepository = (
            DuckdbPhaseOutputMarkerRepository(connection)
        )
        # Per-loader durable output manifests (migration 0011): the reuse
        # no-op path's rehydration source.
        self.loader_manifest = DuckdbLoaderManifestRepository(connection)

        # Feature + Observation + FeatureRelationship overlay reads
        # need ScenarioRepository.
        self.feature: FeatureRepository = DuckdbFeatureRepository(
            connection, self.scenario
        )
        self.feature_relationship: FeatureRelationshipRepository = (
            DuckdbFeatureRelationshipRepository(connection, self.scenario)
        )
        self.observation: ObservationRepository = DuckdbObservationRepository(
            connection, self.scenario
        )
        self.indicator_catalog: IndicatorCatalogRepository = (
            DuckdbIndicatorCatalogRepository(connection)
        )
        self.indicator_result: IndicatorResultRepository = (
            DuckdbIndicatorResultRepository(connection)
        )
        self.report_catalog: ReportCatalogRepository = DuckdbReportCatalogRepository(
            connection
        )
        self.report_run: ReportRunRepository = DuckdbReportRunRepository(connection)
        self.serving: ServingRepository = DuckdbServingRepository(
            connection, feature_repo=self.feature
        )

    def apply_curated_write_batch(self, batch: Any) -> dict[str, list[Any]]:
        """Apply a ``CuratedWriteBatch`` (row or columnar form) atomically.

        Per ``05_DATA_PIPELINE.md`` "CuratedWriteBatch with
        relationships": features + observations + relationships
        produced by one loader step are written in a single
        transaction. The reentrant ``atomic()`` lets each underlying
        repo method keep its own atomic guard while this composer
        owns the outer commit/rollback.
        """
        from ghsci.loaders.columnar import ColumnarCuratedBatch
        from ghsci.storage.curated_batch import apply_row_batch
        from ghsci.storage.duckdb.columnar_apply import apply_columnar_batch
        from ghsci.storage.duckdb.transactions import atomic

        columnar = isinstance(batch, ColumnarCuratedBatch)
        writes_cells = (
            batch.features.type_slug == "grid_cell"
            if columnar
            else any(f.type_slug == "grid_cell" for f in batch.features)
        )
        # The shared row composer runs under unit_of_work(), which delegates to
        # the same reentrant atomic() as the columnar apply, so the cell check
        # below rolls back with the write it refuses.
        with atomic(self._con):
            applied = (
                apply_columnar_batch(self._con, batch)
                if columnar
                else apply_row_batch(self, batch)
            )
            if writes_cells:
                _refuse_two_current_cells_per_key(self._con)
        return applied

    def unit_of_work(self) -> AbstractContextManager[None]:
        """Application-level Unit of Work over this project DB (delegates to the
        duckdb ``atomic()`` primitive). Reentrant: nests cleanly under the
        per-repository ``atomic()`` guards, so a multi-write caller commits
        all-or-nothing."""
        from ghsci.storage.duckdb.transactions import atomic

        return atomic(self._con)

    def close(self) -> None:
        """Close the connection, **then** release the ownership lease.

        The order is the contract. Releasing first would advertise the file as
        available while DuckDB still held it, so the next process — typically the
        apply worker we are handing over to — would take the lease and then fail
        its own open. Idempotent; a close failure still releases the lease, since
        leaving it held would wedge the project until this process exits.
        """
        try:
            self._con.close()
        finally:
            lease, self._lease = self._lease, None
            if lease is not None:
                lease.release()


class DuckdbBackend:
    """Global-tier DuckDB handle.

    Owns the global DuckDB file + a per-project handle cache. M2
    documented per-project ``open_project_backend`` semantics; M4
    enforces them: only one ``DuckdbProjectBackend`` instance per
    ``project_id`` exists in the cache, matching DuckDB's single-
    writer-per-file constraint.

    **Thread safety (Codex M6 review #11; hardened 2026-06)**: this
    backend caches one underlying ``duckdb.DuckDBPyConnection`` per
    global / per-project DB file. DuckDB connections are NOT
    thread-safe; concurrent ``execute()`` / fetch on the *same*
    connection object from different threads races on shared cursor +
    result-set state and produced native **heap corruption** (SIGSEGV)
    when the dispatch thread wrote run/task progress while an API
    thread polled ``GET /runs/{id}`` (+ ``/tasks``) and the Explore map
    read layers on the same connection.

    Both cached connections are therefore wrapped in
    ``ThreadSafeConnection`` (see ``threadsafe.py``): every thread gets
    its own cursor, so DuckDB MVCC isolates concurrent readers from the
    writer with no shared mutable state to corrupt. ``atomic()`` is
    unchanged and still serializes write transactions across threads
    via its per-connection ``RLock`` (keyed on the wrapper instance).
    The M6 caveat — "v1.x will move dispatch onto its own per-thread
    connections" — is now implemented.
    """

    def __init__(self, deployment: DeploymentConfig) -> None:
        self._deployment = deployment
        # Project-tier filesystem work, deliberately a collaborator rather than
        # methods on this class (ADR 0003 §6.1): it is not control-plane work and
        # the SQLite control plane must not inherit an rmtree it cannot use.
        self.project_lifecycle = ProjectLifecycle(deployment)

        global_path = _resolve_global_path(deployment)
        # Acquire the shared cross-process lifecycle lock BEFORE opening DuckDB, so
        # the offline physical-reset command's exclusive lock can prove no API/worker
        # is running. If construction fails after acquiring it, release in the error
        # path (else a crashed constructor would leave the shared lock held).
        self._lifecycle_lock = LifecycleLock.for_global_db(global_path)
        self._lifecycle_lock.acquire_shared()
        # Set before the try so ``close()`` (called from ``__del__`` on a partially
        # constructed instance) always finds them.
        self._project_backends: dict[ProjectId, DuckdbProjectBackend] = {}
        # Guards first-open of a project's cache entry. A map viewport fires many
        # concurrent requests (manifest + region bbox + tiles) — without this two
        # threads could both miss the cache and both open a connection + run
        # migrations on the same file, leaking the loser's connection.
        self._project_backends_lock = threading.Lock()
        try:
            # Warm the extension cache before anything holds a database. The
            # per-connection INSTALL is a no-op once cached; uncached it is an HTTP
            # download that would otherwise run while a project lease is held.
            preinstall_spatial()
            # Migrations run single-threaded on the raw connection at startup;
            # everything afterward goes through the per-thread-cursor wrapper so
            # the orchestrator dispatch thread and API threadpool reads never
            # share a connection object (would cause native heap corruption —
            # see ``threadsafe.py`` + the M6 threading caveat below).
            _global_raw = open_connection(global_path, deployment=deployment)
            # open_connection already loaded the spatial extension; don't repeat it.
            MigrationRunner(_global_raw, load_spatial=False).apply_directory(
                _GLOBAL_MIGRATIONS
            )
            self._global_con: duckdb.DuckDBPyConnection = cast(
                "duckdb.DuckDBPyConnection", ThreadSafeConnection(_global_raw)
            )

            self.project_config: ProjectConfigRepository = (
                DuckdbProjectConfigRepository(self._global_con)
            )
            self.run: RunRepository = DuckdbRunRepository(self._global_con)
            self.task: TaskRepository = DuckdbTaskRepository(self._global_con)
            self.project_layers_manifest: ProjectLayersManifestRepository = (
                DuckdbProjectLayersManifestRepository(self._global_con)
            )
            self.incident: IncidentRepository = DuckdbIncidentRepository(
                self._global_con
            )
        except BaseException:
            self._lifecycle_lock.release()
            raise

    def open_project_backend(self, project_id: ProjectId) -> DuckdbProjectBackend:
        # Fast path: dict.get is atomic under the GIL, so a cache hit needs no lock.
        cached = self._project_backends.get(project_id)
        if cached is not None:
            return cached

        with self._project_backends_lock:
            # Re-check under the lock (another thread may have opened it).
            cached = self._project_backends.get(project_id)
            if cached is not None:
                return cached
            return self._open_project_backend_locked(project_id)

    def close_project_backend(self, project_id: ProjectId) -> bool:
        """Close + evict the cached project backend, releasing its DuckDB file
        lock so another process (the apply worker) can open the project DB
        read-write exclusively. Returns ``True`` if a handle was closed.

        Idempotent: a no-op (returns ``False``) when the project isn't cached.
        After this, the next ``open_project_backend`` lazily re-opens (used to
        re-attach for Explore reads once the worker has finished)."""
        with self._project_backends_lock:
            backend = self._project_backends.pop(project_id, None)
        if backend is None:
            return False
        # close() releases the ownership lease too, and only after DuckDB has let
        # go — which is precisely what makes the handover to an apply worker safe.
        backend.close()
        return True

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

        Composing these as two calls would let a crash between them leave a
        ``failed`` task nobody can explain, or an incident whose run still looks
        in flight — precisely the partial state this port exists to prevent.

        Associations and ``code_version`` are read from the durable rows rather
        than taken from the envelope, which deliberately carries neither: one
        field, one source of truth.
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
        """Run-scoped equivalent, for failures with no task to attach to.

        An abnormal worker exit fails SEVERAL tasks at once, so no single one
        owns the crash; preparation and spawn failures have no task at all.
        """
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
        """A failure that never got as far as creating a run.

        The indicator route resolves schedulability BEFORE opening a run row —
        an empty set is a client-visible 422, not a failed run — so a genuine
        failure there (project-open, catalog sync, resolution) has nothing to
        attach to. ``code_version`` is explicit because there is no run row to
        read it from.
        """
        return self.incident.record(
            IncidentWrite.from_envelope(
                failure, project_id=str(project_id), code_version=code_version
            )
        )

    def unit_of_work(self) -> AbstractContextManager[None]:
        """Application-level Unit of Work over the global DB (delegates to the
        duckdb ``atomic()`` primitive)."""
        from ghsci.storage.duckdb.transactions import atomic

        return atomic(self._global_con)

    def _open_project_backend_locked(
        self, project_id: ProjectId
    ) -> DuckdbProjectBackend:
        path = _resolve_project_path(self._deployment, project_id)
        # Migrate on the raw connection, then wrap: every repo on this
        # backend is shared by API threadpool reads (Explore layers/tiles)
        # and the orchestrator's writes, so each thread must use its own
        # cursor (see ``threadsafe.py``).
        #
        # `open_project_connection` — not `open_connection` — is what makes the
        # ownership guard structural rather than remembered. Every project read in
        # this process funnels through here, so a route cannot forget to check
        # whether an apply worker holds the file: the check is underneath it, and
        # a new route inherits it by existing. This is the single chokepoint that
        # `project_db_locked` asks politely about and callers used to skip.
        raw, lease = open_project_connection(
            path, deployment=self._deployment, role="api"
        )
        # Everything from here on owns that pair, so everything from here on has
        # to hand it back if it fails. ``open_project_connection`` releases the
        # lease only for its own failures; once it has returned, a raise in the
        # migration, the wrapper or the port wiring would leak both — and since
        # the handle is never cached, nothing would ever release them. That is a
        # project bricked for the lifetime of the process: every later open sees
        # the lease held and refuses, and the only cure is a restart.
        try:
            # open_connection already loaded the spatial extension; don't repeat.
            MigrationRunner(raw, load_spatial=False).apply_directory(
                _PROJECT_MIGRATIONS
            )
            con = cast("duckdb.DuckDBPyConnection", ThreadSafeConnection(raw))
            backend = DuckdbProjectBackend(project_id, con, lease=lease)
            # Per-project ingestion_run / indicator_result_set reconciliation
            # pairs with the global-tier pass in ``api.app.create_app``. Gated on
            # the SAME deployment setting (Codex M6 review #10): in a
            # multi-worker deployment with the knob off, this would otherwise
            # still clobber another worker's active ``running`` project-scope
            # rows the first time this worker opens the project. See
            # ``02_DATABASE_ARCHITECTURE.md`` "Cross-DB references and
            # transaction policy".
            if self._deployment.executor.reconcile_orphaned_at_startup:
                backend.ingestion_run.reconcile_orphaned()
                backend.indicator_result.reconcile_orphaned()
                # Full-database orphan audit for curated rows. The per-apply
                # sweeps are scoped to each batch's own retirements, so this is
                # the belt-and-braces pass that catches residue from applies
                # that failed mid-transaction under OLD code (a scoped apply
                # cannot leave any: its sweep and retirements commit together).
                backend.observation.retire_current_for_retired_features()
                backend.feature_relationship.retire_current_for_retired_features()
        except BaseException:
            # Close before release, the same order ``DuckdbProjectBackend.close``
            # keeps: advertising the file as free while DuckDB still holds it is
            # what makes the next opener fail its own open.
            try:
                raw.close()
            finally:
                lease.release()
            raise
        self._project_backends[project_id] = backend
        return backend

    @contextmanager
    def _exclusive_project_files(self, project_id: ProjectId) -> Iterator[None]:
        """Own a project's files outright for the duration of a wipe.

        The ownership lease is *advisory*: it stops code that asks for it, and an
        ``rmtree`` does not ask. So deleting a project's directory has to take the
        lease itself, and hold it across the removal — otherwise a worker could
        acquire the file a microsecond after we checked and find it being deleted
        underneath, which is the one failure mode in this system with no recovery.

        This is the whole guard now. The legacy ``runs``-table check that used to
        precede it was deleted: workflow phases write no legacy run rows, so that
        ledger was blind to exactly the work this protects, and the only thing it
        could still contribute was a false refusal from a pre-cutover row. The
        *polite* answer — "a workflow is running, here is which one" — comes from
        the control plane at the route (``api.project_db.assert_not_busy``); this
        is the answer that cannot be forgotten or raced.

        The claim is taken BEFORE this process drops its own cached handle, and
        for the same reason the launcher takes one (``ghsci.launch.run_launcher``):
        between "the API let go" and "we took the lease" the file belongs to
        nobody, and ``flock`` conflicts per open file description — so the
        analysis and layers polls, re-opening the project in *this very process*,
        used to make a delete refuse itself with "a run is in progress". Nothing
        serialises that window otherwise: ``DbExecutionGate`` is an 8-way
        capacity limiter, not a serializer, and ``_project_backends_lock`` guards
        only the cache dict. ``open_project_connection`` probes the handoff claim
        for every non-worker open, so holding it closes the window for good.

        Closing our handle is *inside* this block rather than at each call site,
        so a caller cannot take the claim and forget to let go of the file.

        ``ProjectDbBusy`` becomes ``ProjectInUseError`` so the route answers 409
        with the vocabulary it already uses for "something is running".
        """
        path = _resolve_project_path(self._deployment, project_id)
        claim = ProjectDbHandoff(path, role="maintenance")
        lease = ProjectDbLease(path, role="maintenance")
        try:
            claim.acquire()
            self.close_project_backend(project_id)
            lease.acquire()
        except ProjectDbBusy as exc:
            # Both releases are idempotent and never raise, so unwinding a
            # partial acquire needs no bookkeeping about how far we got.
            lease.release()
            claim.release()
            # Carry the holder through. It is the only thing that distinguishes
            # "an apply worker is mid-ingest, wait" from "PID 4711 wedged an hour
            # ago, go look at it", and the 409 used to discard it.
            raise ProjectInUseError(
                str(project_id),
                reason=exc.holder.describe() if exc.holder else str(exc),
            ) from exc
        try:
            yield
        finally:
            lease.release()
            claim.release()

    def delete_project(self, project_id: ProjectId) -> None:
        """Delete a project across BOTH tiers and the filesystem:
        global rows (tasks → runs → snapshots → project, in FK order), the
        cached per-project connection, and the per-project DB + artifacts dirs.

        Raises ``UnknownProjectError`` (→ 404) if the project does not exist, and
        ``ProjectInUseError`` (→ 409) if another process owns the project's
        database — deleting it out from under a running worker would corrupt
        state. That refusal comes from ``_exclusive_project_files``, i.e. from
        evidence rather than from a ledger row.

        The claim is taken FIRST, around everything. It used to be taken last,
        after both tiers had already been mutated — so a project that turned out
        to be busy was refused *and* left with its rows deleted, which then read
        as a 404 on the retry. Refusing before touching anything is the only
        version of this that is safe to retry."""
        self.project_config.get_project(project_id)  # → UnknownProjectError if absent
        from ghsci.storage.duckdb.transactions import atomic

        with self._exclusive_project_files(project_id):
            # Global rows, child-first, in TWO transactions — deliberately not
            # one: ``runs.config_snapshot_id`` is a real SQL FK, and DuckDB v1.x
            # rejects the parent (snapshot) DELETE even when the child ``runs``
            # rows were deleted in the same transaction (verified empirically on
            # 1.5.2). So the runs delete must COMMIT before the snapshot delete.
            # A crash between the two leaves a project whose runs/tasks are gone
            # but whose snapshots remain — a re-delete cleans that up.
            with atomic(self._global_con):
                self.task.delete_for_project(project_id)
                self.run.delete_for_project(project_id)
                # Drop the materialized Explore manifest (all build versions) so
                # the global DB keeps no orphaned serving rows for the project.
                self.project_layers_manifest.delete(project_id)
            self.project_config.delete_project(project_id)  # internally atomic
            # Full wipe, diagnostics included: the project itself is being
            # deleted, so nothing is left for its incident records to explain.
            # Contrast ``reset_project``, which keeps runs/ because the project
            # survives.
            self.project_lifecycle.remove_all(project_id)
        # Outside the claims: ``remove_all`` leaves the two lock sidecars because
        # we were holding them, and holding them is what proved nobody else was.
        # Now that both are released the directory is just those files.
        self.project_lifecycle.remove_project_dir(project_id)

    # --- Resumable deletion primitives (PR 1A) ------------------------
    #
    # `delete_project` above is one orchestration guarded by an existence
    # check, which makes it unusable as a resumable stage: after the
    # authoritative row is gone a retry raises `UnknownProjectError` and never
    # reaches the files still on disk. These are the same work, split so each
    # piece is independently re-runnable and treats an absent target as done.
    #
    # The claim is deliberately NOT taken inside each one — the service holds
    # it across a whole advancement window, and the sidecar two-step below only
    # works if one caller owns both sides of it.

    def exclusive_project_files(self, project_id: ProjectId) -> Any:
        """The project-database claim, for a caller advancing several stages.

        Public because the deletion service needs to hold it across primitives;
        `ProjectDbBusy` still surfaces as `ProjectInUseError`, so a busy project
        is refused on evidence rather than on a ledger row.
        """

        return self._exclusive_project_files(project_id)

    def compact_project_storage(self, project_id: ProjectId) -> tuple[int, int]:
        """Rewrite one project database into a fresh file and swap it in.

        DuckDB frees deleted blocks for reuse but never shrinks the file, so
        after a large retention prune the bytes stay allocated. The only way to
        return them to the filesystem is a full copy: attach a new file, ``COPY
        FROM DATABASE``, then atomically swap. Runs under the exclusive project
        claim (busy project ⇒ ``ProjectInUseError``); the lease sidecars are
        coordination metadata and are deliberately untouched. Returns
        ``(bytes_before, bytes_after)``.

        The swap keeps the old file as ``project.duckdb.pre-compact`` until the
        new one is in place, then removes it — a crash mid-swap leaves either
        the old file still named ``project.duckdb`` or a complete new one, never
        neither.
        """
        import duckdb as _duckdb

        path = _resolve_project_path(self._deployment, project_id)
        if not path.exists():
            raise NotFoundError(f"project database {path} does not exist")
        with self._exclusive_project_files(project_id):
            before = path.stat().st_size
            fresh = path.with_name("project.compacting.duckdb")
            backup = path.with_name("project.duckdb.pre-compact")
            for leftover in (fresh, backup):
                leftover.unlink(missing_ok=True)
            # ``COPY FROM DATABASE`` and ``EXPORT/IMPORT DATABASE`` both fail
            # on this schema (FK table order; view-on-view order). Owning the
            # order is simpler than fighting it: build the fresh file through
            # the SAME migrations that built the original — schema, views,
            # RTREE indexes and constraints all correct by construction — then
            # move data table-by-table, parents before children.
            con = _duckdb.connect(str(fresh))
            try:
                MigrationRunner(con).apply_directory(_PROJECT_MIGRATIONS)
                con.execute(f"ATTACH '{path}' AS src (READ_ONLY)")
                tables = [
                    (schema, table)
                    for schema, table in con.execute(
                        "SELECT schema_name, table_name FROM duckdb_tables() "
                        "WHERE database_name = 'src' "
                        "ORDER BY schema_name, table_name"
                    ).fetchall()
                    # The fresh file's migration ledger is already correct.
                    if table != "_migration"
                ]
                parents: dict[tuple[str, str], set[str]] = {
                    key: set() for key in tables
                }
                for schema, table, referenced in con.execute(
                    "SELECT schema_name, table_name, referenced_table "
                    "FROM duckdb_constraints() "
                    "WHERE database_name = 'src' "
                    "AND constraint_type = 'FOREIGN KEY'"
                ).fetchall():
                    if (schema, table) in parents and referenced != table:
                        parents[(schema, table)].add(referenced)
                ordered: list[tuple[str, str]] = []
                placed: set[str] = set()
                remaining = dict(parents)
                while remaining:
                    ready = sorted(
                        key for key, needs in remaining.items() if needs <= placed
                    )
                    if not ready:  # FK cycle — impossible in this schema
                        raise PreconditionFailedError(
                            "project schema has a foreign-key cycle; "
                            f"cannot order tables: {sorted(remaining)}"
                        )
                    for key in ready:
                        ordered.append(key)
                        placed.add(key[1])
                        del remaining[key]
                fresh_tables = {
                    (schema, table)
                    for schema, table in con.execute(
                        "SELECT schema_name, table_name FROM duckdb_tables() "
                        "WHERE database_name = current_database()"
                    ).fetchall()
                }
                for schema, table in ordered:
                    if (schema, table) in fresh_tables:
                        con.execute(
                            f'INSERT INTO "{schema}"."{table}" '
                            f'SELECT * FROM src."{schema}"."{table}"'
                        )
                    else:
                        # Bookkeeping tables created at runtime with
                        # CREATE TABLE IF NOT EXISTS (outside the migration
                        # set). Recreate shape+data; their owner re-asserts
                        # constraints on next use, exactly as on first boot.
                        con.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
                        con.execute(
                            f'CREATE TABLE "{schema}"."{table}" AS '
                            f'SELECT * FROM src."{schema}"."{table}"'
                        )
                con.execute("DETACH src")
                con.execute("CHECKPOINT")
            finally:
                con.close()
            path.rename(backup)
            try:
                fresh.rename(path)
            except OSError:
                backup.rename(path)  # roll back — the old file is intact
                raise
            backup.unlink(missing_ok=True)
            after = path.stat().st_size
        return before, after

    def delete_project_records_if_present(self, project_id: ProjectId) -> bool:
        """Global-tier rows for one project. Returns whether anything existed.

        Two transactions, not one, for the reason `delete_project` documents:
        `runs.config_snapshot_id` is a real FK and DuckDB v1.x rejects the
        parent DELETE even when the child rows went in the same transaction.
        A crash between them leaves snapshots behind, and re-running finishes
        the job — which is exactly what this variant exists to allow.

        Caller holds the claim.
        """

        from ghsci.storage.duckdb.transactions import atomic

        with atomic(self._global_con):
            self.task.delete_for_project(project_id)
            self.run.delete_for_project(project_id)
            self.project_layers_manifest.delete(project_id)
        return self.project_config.delete_project_if_present(project_id)

    def remove_project_storage_if_present(self, project_id: ProjectId) -> None:
        """The project's database contents and artifacts.

        Leaves the two `flock` sidecars, because the caller is holding them —
        unlinking a locked file leaves the holder locking an unnamed inode
        while the next acquirer creates a fresh one and excludes nobody.
        `remove_project_directory_if_present` finishes once the claim is
        released. Already idempotent; named `_if_present` so the stage list
        reads uniformly.

        Caller holds the claim.
        """

        self.project_lifecycle.remove_all(project_id)

    def remove_project_directory_if_present(self, project_id: ProjectId) -> None:
        """Drop the now lock-only directory. **Caller must have released the
        claim** — that release is also the proof nobody else held it."""

        self.project_lifecycle.remove_project_dir(project_id)

    def verify_project_absent(self, project_id: ProjectId) -> list[str]:
        """What, if anything, this tier still holds for the project.

        Empty means clean. Returned rather than raised so the deletion ledger
        can record a specific remainder and retry it, instead of a stage that
        merely says it failed.
        """

        remaining: list[str] = []
        try:
            self.project_config.get_project(project_id)
        except UnknownProjectError:
            pass
        else:
            remaining.append("projects row")
        row = self._global_con.execute(
            "SELECT count(*) FROM runs WHERE project_id = ?", [str(project_id)]
        ).fetchone()
        if row is not None and int(row[0]):
            remaining.append(f"{int(row[0])} runs")
        if self.project_lifecycle.project_dir(project_id).exists():
            remaining.append("project directory")
        if self.project_lifecycle.artifacts_dir(project_id).exists():
            remaining.append("artifacts directory")
        return remaining

    def reset_project(self, project_id: ProjectId) -> None:
        """Wipe a project's DATA but KEEP its identity. Deletes the project's
        runs+tasks (global tier) and its per-project spatial DB + durable
        artifacts (filesystem), while leaving the ``projects`` row, draft, and
        config snapshots intact — so a subsequent apply re-ingests from scratch
        (``_open_project_backend_locked`` re-creates + re-migrates the dropped
        DB file on the next open). The data-only counterpart to
        ``delete_project``; used by Settings → Maintenance "Reset project data".

        Raises ``UnknownProjectError`` (→ 404) if the project does not exist, and
        ``ProjectInUseError`` (→ 409) if another process owns the project's
        database (see ``delete_project``)."""
        self.project_config.get_project(project_id)  # → UnknownProjectError if absent
        from ghsci.storage.duckdb.transactions import atomic

        # Claim first, for the same reason ``delete_project`` does: a reset that
        # wiped the global rows and *then* discovered the project was busy left
        # a project pointing at data it no longer had.
        with self._exclusive_project_files(project_id):
            # Runs+tasks only — snapshots and the project row are deliberately
            # kept. tasks before runs (FK order, ``tasks.run_id``).
            with atomic(self._global_con):
                self.task.delete_for_project(project_id)
                self.run.delete_for_project(project_id)
                # Drop the materialized Explore manifest so a wiped-then-not-yet-
                # re-applied project carries no stale serving rows globally.
                self.project_layers_manifest.delete(project_id)
            # Artifacts are wiped EXCEPT ``runs/``: reset is the recovery action
            # for exactly the failures those logs explain, and the incident rows
            # that survive a reset point at these files by URI.
            self.project_lifecycle.remove_data_keeping_diagnostics(project_id)

    def delete_indicator_results(self, project_id: ProjectId) -> int:
        """Delete every indicator result for one project (features, observations,
        and config are kept) — the data-only "recompute from scratch" cleanup.
        Raises ``UnknownProjectError`` (→404). Returns the result-set count
        removed; 0 (no-op) when the project's DB was never materialized (so we
        never create an empty DB)."""
        self.project_config.get_project(project_id)  # → UnknownProjectError (404)
        if not _resolve_project_path(self._deployment, project_id).exists():
            return 0
        return int(self.open_project_backend(project_id).indicator_result.delete_all())

    def delete_all_indicator_results(self) -> int:
        """Delete indicator results across ALL projects (features + config kept).
        Skips never-materialized projects (no results, and must not get an empty
        DB). Returns the total result-set count removed. Idempotent."""
        total = 0
        for record in self.project_config.list_projects():
            if not _resolve_project_path(self._deployment, record.id).exists():
                continue
            total += int(
                self.open_project_backend(record.id).indicator_result.delete_all()
            )
        return total

    def close_all_project_backends(self) -> None:
        """Close + evict EVERY cached per-project handle (release all project-DB file
        locks). Detach the handles under ``_project_backends_lock``, then close the
        detached connections outside the lock. Idempotent. Used by ``purge_global_state``
        (before a global wipe) and ``close``."""
        lock = getattr(self, "_project_backends_lock", None)
        if lock is None:  # partially constructed instance
            return
        with lock:
            detached = list(self._project_backends.values())
            self._project_backends.clear()
        for backend in detached:
            try:
                backend.close()
            except Exception:  # noqa: BLE001 - best-effort close
                _log.warning("closing a cached project backend failed", exc_info=True)

    def purge_global_state(self) -> None:
        """Delete ALL global application rows, preserving schema + ``_migration`` (the
        online factory reset's logical wipe). Uses direct SQL — NOT a per-project loop,
        which would miss crash-orphaned rows (snapshots/manifests unreachable from
        ``projects``). Closes every cached project backend first. The caller
        (``routes/system.py``) refuses while a workflow is live; there is no
        second guard here, because the ledger this used to re-check inside the
        transaction has had no writer since the workflow cutover.

        Two transactions because ``runs.config_snapshot_id`` is a real FK: DuckDB rejects
        the parent (snapshot) DELETE in the same transaction that deletes the child
        ``runs`` rows, so runs must COMMIT first (verified for ``delete_project``). A
        failure between the two leaves a valid, retryable partial purge. ``CHECKPOINT`` is
        best-effort (a warning, not a reset failure): the logical contents are gone even
        if the file is not compacted."""
        from ghsci.storage.duckdb.transactions import atomic

        self.close_all_project_backends()
        with atomic(self._global_con):
            self._global_con.execute("DELETE FROM tasks")
            self._global_con.execute("DELETE FROM runs")
            self._global_con.execute("DELETE FROM project_layers_manifest")
        with atomic(self._global_con):
            self._global_con.execute("DELETE FROM project_config_snapshot")
            self._global_con.execute("DELETE FROM projects")
        try:
            self._global_con.execute("CHECKPOINT")
        except Exception:  # noqa: BLE001 - checkpoint is best-effort
            _log.warning("global DB CHECKPOINT after purge failed", exc_info=True)

    def close(self) -> None:
        """Close the global connection + every cached per-project handle, then release
        the cross-process lifecycle lock — ALWAYS after closing DuckDB, and idempotent."""
        self.close_all_project_backends()
        con = getattr(self, "_global_con", None)
        if con is not None:
            con.close()
        lock = getattr(self, "_lifecycle_lock", None)
        if lock is not None:
            lock.release()

    # Context-manager + best-effort __del__ safety net so a forgotten
    # close() doesn't leak DuckDB file handles in long-running
    # processes (FastAPI lifespan, scripts, tests).
    def __enter__(self) -> DuckdbBackend:
        return self

    def __exit__(self, *_exc_info: Any) -> None:
        self.close()

    def __del__(self) -> None:
        if sys.is_finalizing():
            # Closing now would take the process-wide serialization lock, and at
            # this point the thread holding it may already have been stopped by
            # the interpreter — an unbounded wait that nothing will ever satisfy,
            # hanging exit. There is nothing to protect anyway: the process is
            # going, and the OS reclaims the file handles while the kernel drops
            # every flock. This is the one place the blocking close is unsafe,
            # which is why ``ThreadSafeConnection.close`` no longer weakens
            # itself with a timeout to cover it.
            return
        try:
            self.close()
        except Exception:
            # __del__ must never raise; the connection may already be
            # gone if Python is shutting down.
            pass


__all__ = ["DuckdbBackend", "DuckdbProjectBackend"]
