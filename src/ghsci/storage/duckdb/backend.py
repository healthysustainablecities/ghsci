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

import json
import logging
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import duckdb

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
from ghsci.storage.interfaces.project_config import ProjectInUseError
from ghsci.storage.lifecycle_lock import LifecycleLock
from ghsci.storage.project_lease import ProjectDbBusy, ProjectDbLease
from ghsci.storage.project_lifecycle import ProjectLifecycle

if TYPE_CHECKING:
    # Port Protocols typed onto the composed-backend attributes below so
    # ``mypy --strict`` verifies (a) each adapter structurally conforms to its
    # port and (b) every ``self.<port>.method(...)`` call site. Imported under
    # TYPE_CHECKING because the concrete adapters are imported lazily inside
    # ``__init__`` to break an import cycle; the Protocols carry no such cycle
    # (no ``interfaces/`` module imports ``storage.duckdb``).
    from ghsci.storage.interfaces import (
        DatasetPresetRepository,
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
    "dataset_preset",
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
        from ghsci.storage.catalog_registry import RegistryDatasetPresetRepository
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

        # dataset_preset reads from the in-process registry on both
        # backends in v1 (Layer A reference; the catalog.dataset_preset
        # DB table is reserved for the future PostgreSQL backend).
        self.dataset_preset: DatasetPresetRepository = RegistryDatasetPresetRepository()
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
        """Apply a ``CuratedWriteBatch`` atomically.

        Per ``05_DATA_PIPELINE.md`` "CuratedWriteBatch with
        relationships": features + observations + relationships
        produced by one loader step are written in a single
        transaction. The reentrant ``atomic()`` lets each underlying
        repo method keep its own atomic guard while this composer
        owns the outer commit/rollback.
        """
        from ghsci.storage._batch_resolver import (
            build_feature_reference_map,
            resolve_observation_writes,
            resolve_relationship_writes,
        )
        from ghsci.storage.duckdb.transactions import atomic

        with atomic(self._con):
            feature_writes = list(batch.features)
            features = self.feature.bulk_insert_features(feature_writes)
            ref_map = build_feature_reference_map(feature_writes, features)
            self.observation.retire_current_for_retired_features()
            self.feature_relationship.retire_current_for_retired_features()
            observations = self.observation.bulk_upsert_current_observations(
                resolve_observation_writes(batch.observations, ref_map)
            )
            relationships = self.feature_relationship.bulk_upsert_current_relationships(
                resolve_relationship_writes(batch.relationships, ref_map)
            )
        return {
            "features": features,
            "observations": observations,
            "relationships": relationships,
        }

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
        # open_connection already loaded the spatial extension; don't repeat it.
        MigrationRunner(raw, load_spatial=False).apply_directory(_PROJECT_MIGRATIONS)
        con = cast("duckdb.DuckDBPyConnection", ThreadSafeConnection(raw))
        backend = DuckdbProjectBackend(project_id, con, lease=lease)
        # Per-project ingestion_run / indicator_result_set reconciliation pairs with the
        # global-tier pass in ``api.app.create_app``. Gated on the
        # SAME deployment setting (Codex M6 review #10): in a
        # multi-worker deployment with the knob off, this would
        # otherwise still clobber another worker's active
        # ``running`` project-scope rows the first time this worker
        # opens the project. See ``02_DATABASE_ARCHITECTURE.md``
        # "Cross-DB references and transaction policy".
        if self._deployment.executor.reconcile_orphaned_at_startup:
            backend.ingestion_run.reconcile_orphaned()
            backend.indicator_result.reconcile_orphaned()
        self._project_backends[project_id] = backend
        return backend

    def open_apply_atomic(
        self,
        project_id: ProjectId,
        config: Any,
        *,
        kind: Any = "data_preparation",
        intent_json: dict[str, Any],
        scenario_id: Any,
        created_by: str,
        code_version: str,
        trace_context: str | None,
    ) -> tuple[Any, Any, bool]:
        """Atomically: check for in-flight + (if none) create snapshot
        + open run. Returns ``(run_row, snapshot, was_opened)``.

        Codex M6 review #23: previously snapshot creation happened
        before the ownership gate. A race-loser inserted a snapshot
        for a config it never owned, polluting history and consuming
        ``config_version``. Folding both writes into one transaction
        means a 409 path inserts NOTHING — neither snapshot nor run.

        On the in-flight branch, the existing run's snapshot is
        returned so callers can still produce the replay/conflict
        response without a follow-up read.
        """
        from uuid import uuid4

        from ghsci.storage.duckdb.transactions import atomic
        from ghsci.storage.ids import RunId
        from ghsci.storage.interfaces.project_config import UnknownProjectError

        with atomic(self._global_con):
            existing = self.run.find_in_flight(project_id, scenario_id)
            if existing is not None:
                existing_snap = self.project_config.get_snapshot(
                    existing.config_snapshot_id
                )
                return existing, existing_snap, False
            # Codex M6 review #25: project-row insert moved INSIDE
            # the gate so race-losers cannot mutate project intent
            # before learning they lost. Idempotent on project_id;
            # ``save_intent`` is a no-op when codename/name are
            # unchanged. For the first apply only the gate winner
            # gets to write the project row.
            try:
                self.project_config.get_project(project_id)
            except UnknownProjectError:
                self.project_config.save_intent(project_id, config)
            snapshot = self.project_config.create_snapshot(
                project_id, config, source="api", code_version=code_version
            )
            run_id = uuid4()
            now = datetime.now(UTC)
            self._global_con.execute(
                "INSERT INTO runs "
                "(id, project_id, config_snapshot_id, kind, intent_json, "
                " scenario_id, status, created_by, code_version, "
                " trace_context, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
                [
                    run_id,
                    project_id,
                    snapshot.id,
                    kind,
                    json.dumps(intent_json),
                    scenario_id,
                    created_by,
                    code_version,
                    trace_context,
                    now,
                ],
            )
            # Read the row back INSIDE the transaction: if this raises, the
            # whole open rolls back, preserving the contract that a raise
            # means nothing was inserted — the all-or-nothing contract any
            # future second backend must also honor.
            run_row = self.run.get(RunId(run_id))
        return run_row, snapshot, True

    @contextmanager
    def _exclusive_project_files(self, project_id: ProjectId) -> Iterator[None]:
        """Own a project's files outright for the duration of a wipe.

        The ownership lease is *advisory*: it stops code that asks for it, and an
        ``rmtree`` does not ask. So deleting a project's directory has to take the
        lease itself, and hold it across the removal — otherwise a worker could
        acquire the file a microsecond after we checked and find it being deleted
        underneath, which is the one failure mode in this system with no recovery.

        The in-flight-run check above (``find_in_flight``) is a *different*
        question and no longer sufficient on its own: workflow phases write no
        legacy run rows, so that ledger is blind to exactly the work this guards.

        ``ProjectDbBusy`` becomes ``ProjectInUseError`` so the route answers 409
        with the vocabulary it already uses for "something is running".
        """
        path = _resolve_project_path(self._deployment, project_id)
        lease = ProjectDbLease(path, role="maintenance")
        try:
            lease.acquire()
        except ProjectDbBusy as exc:
            raise ProjectInUseError(str(project_id)) from exc
        try:
            yield
        finally:
            lease.release()

    def delete_project(self, project_id: ProjectId) -> None:
        """Delete a project across BOTH tiers and the filesystem:
        global rows (tasks → runs → snapshots → project, in FK order), the
        cached per-project connection, and the per-project DB + artifacts dirs.

        Raises ``UnknownProjectError`` (→ 404) if the project does not exist,
        and ``ProjectInUseError`` (→ 409) if a run is in flight — deleting the
        per-project DB out from under a running worker would corrupt state."""
        self.project_config.get_project(project_id)  # → UnknownProjectError if absent
        if self.run.find_in_flight(project_id, None) is not None:
            raise ProjectInUseError(str(project_id))
        # Global rows, child-first, in TWO transactions — deliberately not one:
        # ``runs.config_snapshot_id`` is a real SQL FK, and DuckDB v1.x rejects
        # the parent (snapshot) DELETE even when the child ``runs`` rows were
        # deleted in the same transaction (verified empirically on 1.5.2). So
        # the runs delete must COMMIT before the snapshot delete. A crash
        # between the two leaves a project whose runs/tasks are gone but whose
        # snapshots remain — a re-delete cleans that up.
        from ghsci.storage.duckdb.transactions import atomic

        with atomic(self._global_con):
            self.task.delete_for_project(project_id)
            self.run.delete_for_project(project_id)
            # Drop the materialized Explore manifest (all build versions) so the
            # global DB keeps no orphaned serving rows for the deleted project.
            self.project_layers_manifest.delete(project_id)
        self.project_config.delete_project(project_id)  # internally atomic
        # Release the cached connection (frees the DuckDB file lock) before unlink.
        self.close_project_backend(project_id)
        # Full wipe, diagnostics included: the project itself is being deleted,
        # so nothing is left for its incident records to explain. Contrast
        # ``reset_project``, which keeps runs/ because the project survives.
        with self._exclusive_project_files(project_id):
            self.project_lifecycle.remove_all(project_id)

    def reset_project(self, project_id: ProjectId) -> None:
        """Wipe a project's DATA but KEEP its identity. Deletes the project's
        runs+tasks (global tier) and its per-project spatial DB + durable
        artifacts (filesystem), while leaving the ``projects`` row, draft, and
        config snapshots intact — so a subsequent apply re-ingests from scratch
        (``_open_project_backend_locked`` re-creates + re-migrates the dropped
        DB file on the next open). The data-only counterpart to
        ``delete_project``; used by Settings → Maintenance "Reset project data".

        Raises ``UnknownProjectError`` (→ 404) if the project does not exist,
        and ``ProjectInUseError`` (→ 409) if a run is in flight — wiping the
        per-project DB out from under a running worker would corrupt state."""
        self.project_config.get_project(project_id)  # → UnknownProjectError if absent
        if self.run.find_in_flight(project_id, None) is not None:
            raise ProjectInUseError(str(project_id))
        from ghsci.storage.duckdb.transactions import atomic

        # Runs+tasks only — snapshots and the project row are deliberately kept.
        # tasks before runs (FK order, ``tasks.run_id``).
        with atomic(self._global_con):
            self.task.delete_for_project(project_id)
            self.run.delete_for_project(project_id)
            # Drop the materialized Explore manifest so a wiped-then-not-yet-
            # re-applied project carries no stale serving rows in the global DB.
            self.project_layers_manifest.delete(project_id)
        # Release the cached connection (frees the DuckDB file lock) before unlink.
        self.close_project_backend(project_id)
        # Artifacts are wiped EXCEPT ``runs/``: reset is the recovery action for
        # exactly the failures those logs explain, and the incident rows that
        # survive a reset point at these files by URI.
        with self._exclusive_project_files(project_id):
            self.project_lifecycle.remove_data_keeping_diagnostics(project_id)

    def delete_all_projects(self) -> None:
        """Delete every project across both tiers + the filesystem (loops
        ``delete_project``). Refuses with ``ProjectInUseError`` (→ 409) if ANY
        run is in flight. Multi-step and **not** transactional — like
        ``delete_project`` it is safe to re-run: a crash mid-loop leaves a
        partially-cleaned system that a retry finishes. This owns only the DB
        tiers + per-project dirs; the cross-project download cache + scratch are
        cleared by the caller (``maintenance_service.factory_reset``) — which is
        the full "factory reset" concept (DB + filesystem)."""
        inflight = self.run.find_any_in_flight()
        if inflight is not None:
            raise ProjectInUseError(str(inflight.project_id))
        for record in self.project_config.list_projects():
            self.delete_project(record.id)

    def delete_indicator_results(self, project_id: ProjectId) -> int:
        """Delete every indicator result for one project (features, observations,
        and config are kept) — the data-only "recompute from scratch" cleanup.
        Raises ``UnknownProjectError`` (→404); ``ProjectInUseError`` (→409) if a
        run is in flight. Returns the result-set count removed; 0 (no-op) when the
        project's DB was never materialized (so we never create an empty DB)."""
        self.project_config.get_project(project_id)  # → UnknownProjectError (404)
        if self.run.find_in_flight(project_id, None) is not None:
            raise ProjectInUseError(str(project_id))
        if not _resolve_project_path(self._deployment, project_id).exists():
            return 0
        return int(self.open_project_backend(project_id).indicator_result.delete_all())

    def delete_all_indicator_results(self) -> int:
        """Delete indicator results across ALL projects (features + config kept).
        Refuses with ``ProjectInUseError`` (→409) if ANY run is in flight. Skips
        never-materialized projects (no results, and must not get an empty DB).
        Returns the total result-set count removed. Idempotent."""
        inflight = self.run.find_any_in_flight()
        if inflight is not None:
            raise ProjectInUseError(str(inflight.project_id))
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
        ``projects``). Refuses with ``ProjectInUseError`` (→409) if any run is in flight,
        and closes every cached project backend first.

        Two transactions because ``runs.config_snapshot_id`` is a real FK: DuckDB rejects
        the parent (snapshot) DELETE in the same transaction that deletes the child
        ``runs`` rows, so runs must COMMIT first (verified for ``delete_project``). A
        failure between the two leaves a valid, retryable partial purge. ``CHECKPOINT`` is
        best-effort (a warning, not a reset failure): the logical contents are gone even
        if the file is not compacted."""
        from ghsci.storage.duckdb.transactions import atomic

        inflight = self.run.find_any_in_flight()
        if inflight is not None:
            raise ProjectInUseError(str(inflight.project_id))
        self.close_all_project_backends()
        with atomic(self._global_con):
            # Re-check inside the transaction: holding the global write lock, no run can
            # transition to in-flight between the pre-check and the delete.
            inflight = self.run.find_any_in_flight()
            if inflight is not None:
                raise ProjectInUseError(str(inflight.project_id))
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
        try:
            self.close()
        except Exception:
            # __del__ must never raise; the connection may already be
            # gone if Python is shutting down.
            pass


__all__ = ["DuckdbBackend", "DuckdbProjectBackend"]
