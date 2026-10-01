"""Backend-handle Protocols — the per-project and global storage handles the
application actually holds.

Per ``02_DATABASE_ARCHITECTURE.md`` the storage surface is two tiers: a global
orchestration handle (projects, snapshots, runs, tasks) and a per-project handle
(every ``catalog.*`` / ``curated.*`` / ``serving.*`` table). Orchestration, the
resolver, and the API services consume these handles — previously typed ``Any``,
so ``mypy --strict`` could not catch a method rename or signature drift on the
apply path (the highest-traffic write surface).

These Protocols type that contract. They are **structural** (PEP 544): the
concrete ``DuckdbBackend`` (and any future PostgreSQL
adapter) do NOT inherit them — they conform by shape, verified by ``mypy
--strict`` plus the adapter contract tests. Each repository attribute is typed
as its existing port Protocol, so the whole handle is a typed composition of the
per-port contracts (Interface Segregation).
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, Protocol

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    ReportRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.feature_relationship import (
    FeatureRelationshipRepository,
)
from ghsci.storage.interfaces.feature_type import FeatureTypeRepository
from ghsci.storage.interfaces.file_asset import FileAssetRepository
from ghsci.storage.interfaces.incident import (
    FailureEnvelope,
    IncidentRecord,
    IncidentRepository,
)
from ghsci.storage.interfaces.indicator_catalog import IndicatorCatalogRepository
from ghsci.storage.interfaces.indicator_result import IndicatorResultRepository
from ghsci.storage.interfaces.ingestion_quarantine import (
    IngestionQuarantineRepository,
)
from ghsci.storage.interfaces.ingestion_run import IngestionRunRepository
from ghsci.storage.interfaces.observation import ObservationRepository
from ghsci.storage.interfaces.phase_output_marker import (
    PhaseOutputMarkerRepository,
)
from ghsci.storage.interfaces.project_config import (
    ProjectConfigRepository,
)
from ghsci.storage.interfaces.project_layers_manifest import (
    ProjectLayersManifestRepository,
)
from ghsci.storage.interfaces.report import (
    ReportCatalogRepository,
    ReportRunRepository,
)
from ghsci.storage.interfaces.run import (
    RunProgressWriter,
    RunRepository,
    RunRow,
    RunStatus,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.interfaces.serving import ServingRepository
from ghsci.storage.interfaces.source_catalog import SourceCatalogRepository
from ghsci.storage.interfaces.task import (
    TaskProgressWriter,
    TaskRepository,
    TaskRow,
    TaskStatus,
)


class ProjectBackend(Protocol):
    """Per-project handle: the 15 curated/catalog/serving repository ports plus
    the curated-write entrypoint (the Unit-of-Work boundary for one loader step).

    ``apply_curated_write_batch`` is the transactional write seam — features,
    observations, and relationships from one step land atomically (the duckdb
    adapter wraps it in ``atomic()``; any backend applies the batch
    all-or-nothing).
    """

    project_id: ProjectId

    @property
    def is_database_invalidated(self) -> bool:
        """Whether a fatal error invalidated this project's storage handle.

        Backend-neutral by intent: the embedded engine poisons a file handle on
        a native fatal, while a server backend recovers via its pool and may
        constantly answer ``False``. A port rather than a raw-connection
        reach-through, because the caller is domain code (loader failure
        bookkeeping) asking *while handling* the original failure — so it must
        never touch the database or raise."""
        ...

    def interrupt_running_statements(self) -> None:
        """Cancel the statements this process is running on this project.

        Callable from any thread, including a signal handler's helper thread;
        returns without waiting. Each interrupted statement raises its engine's
        cancellation error in the thread that issued it. A run cancel needs
        this because the cancel flag is only polled between tasks."""
        ...

    source_catalog: SourceCatalogRepository
    ingestion_run: IngestionRunRepository
    ingestion_quarantine: IngestionQuarantineRepository
    file_asset: FileAssetRepository
    feature_type: FeatureTypeRepository
    feature: FeatureRepository
    feature_relationship: FeatureRelationshipRepository
    observation: ObservationRepository
    indicator_catalog: IndicatorCatalogRepository
    indicator_result: IndicatorResultRepository
    report_catalog: ReportCatalogRepository
    report_run: ReportRunRepository
    serving: ServingRepository
    scenario: ScenarioRepository
    # The project-side half of cross-database publication (ADR 0003 D12). It
    # belongs to this tier rather than the control plane because the marker
    # attests to analytical state, and the whole point of writing it first is
    # that it commits with the database that state lives in.
    phase_output_marker: PhaseOutputMarkerRepository

    def apply_curated_write_batch(self, batch: Any) -> dict[str, list[Any]]:
        """Atomically apply a ``CuratedWriteBatch`` (features + observations +
        relationships); returns the persisted rows keyed by kind."""
        ...

    def unit_of_work(self) -> AbstractContextManager[None]:
        """Open an application-level **Unit of Work** over this project DB: every
        write inside the ``with`` block commits together, or rolls back on
        exception (DuckDB). The backend-agnostic transactional seam — multi-write
        application operations (e.g. the resolver's project provisioning) use this
        instead of the duckdb-internal ``atomic()`` primitive it delegates to
        (which domain code may not import, per 03_STORAGE_ABSTRACTION.md). DuckDB
        applies the batch in one transaction (all-or-nothing)."""
        ...


class RunTaskBackend(Protocol):
    """The narrow global-backend surface the Orchestrator needs: the run + task
    lifecycle-write repositories. Both the full ``GlobalBackend`` and the
    worker's event-emitting ``WorkerGlobalBackend`` stand-in satisfy it — the
    orchestrator never touches project lifecycle or the other global repos
    (Interface Segregation), so it is typed to this minimal contract.

    ``run`` / ``task`` are read-only properties (not bare attributes) so the
    member is covariant: the concrete ``_RunNamespace`` / ``_TaskNamespace``
    worker stand-ins (subtypes of the writer protocols) satisfy it. The
    orchestrator only ever reads them.
    """

    @property
    def run(self) -> RunProgressWriter: ...
    @property
    def task(self) -> TaskProgressWriter: ...


class OrchestrationProgressBackend(Protocol):
    """What the Orchestrator needs: run/task progress, plus the two ports that
    persist a failure and its terminal state TOGETHER.

    Narrower than ``GlobalBackend`` on purpose (Interface Segregation — the
    orchestrator never touches project lifecycle), and deliberately WITHOUT
    ``incident`` or ``unit_of_work``: the ports below own the transaction, so
    exposing either would let a caller compose the two writes non-atomically,
    and would force the worker's event-emitting stand-in to implement a
    meaningless no-op repository and no-op transaction.

    ``run`` / ``task`` are read-only properties so the member stays covariant —
    the worker's ``_RunNamespace`` / ``_TaskNamespace`` subtypes satisfy it.
    """

    @property
    def run(self) -> RunProgressWriter: ...
    @property
    def task(self) -> TaskProgressWriter: ...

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
        """Persist the incident and the task's terminal state atomically.

        Either both land or neither does. A task that reached ``failed`` with no
        incident is unexplainable after the fact; an incident with no terminal
        task looks like a run still in flight.
        """
        ...

    def complete_run_with_incident(
        self,
        run_id: RunId,
        *,
        failure: FailureEnvelope,
        status: RunStatus,
        completed_at: datetime,
        error: str,
    ) -> RunRow:
        """Run-scoped equivalent, for failures with no task to attach to:
        preparation, project-open, spawn, and abnormal worker exit (which fails
        several tasks at once, so no single one owns the crash)."""
        ...


class ProjectIncidentRecorder(Protocol):
    """Records a failure that never got as far as creating a run.

    Separate from ``OrchestrationProgressBackend`` because the worker's global
    stand-in **cannot** implement it — it has no global database to write to —
    and a single combined protocol would therefore fail strict typing for it.
    """

    def record_project_incident(
        self, project_id: ProjectId, *, failure: FailureEnvelope, code_version: str
    ) -> IncidentRecord:
        """``code_version`` is explicit here: with no run row there is nothing to
        read it from."""
        ...


class GlobalBackend(OrchestrationProgressBackend, ProjectIncidentRecorder, Protocol):
    """Global orchestration handle: the 5 global ports plus project lifecycle
    and the atomic apply-open boundary.

    Composes the two narrower failure-persistence protocols rather than
    redeclaring their methods: the full backend genuinely has both capabilities,
    while the orchestrator and the worker's stand-in each depend on only the
    slice they can actually satisfy.

    ``close_project_backend`` releases a cached per-project handle so the apply
    subprocess can open the project DB exclusively (DuckDB is
    single-writer-per-file).
    """

    project_config: ProjectConfigRepository
    run: RunRepository
    task: TaskRepository
    project_layers_manifest: ProjectLayersManifestRepository
    incident: IncidentRepository

    def open_project_backend(self, project_id: ProjectId) -> ProjectBackend:
        """Return the per-project handle (cached per project_id)."""
        ...

    def close_project_backend(self, project_id: ProjectId) -> bool:
        """Evict + close a cached per-project handle, releasing whatever
        exclusivity the backend holds for it (a file lock on the embedded
        engine; nothing on a pooled server backend, whose implementation is a
        no-op). ``True`` if one was closed; idempotent no-op otherwise."""
        ...

    def delete_project(self, project_id: ProjectId) -> None: ...
    def reset_project(self, project_id: ProjectId) -> None: ...
    def delete_indicator_results(self, project_id: ProjectId) -> int: ...
    def delete_all_indicator_results(self) -> int: ...

    # -- resumable deletion primitives --------------------------------
    # The durable deletion service (``ghsci.api.deletion_service``) drives
    # these one stage at a time; every one must treat an absent target as
    # success so a crashed stage can replay.

    def exclusive_project_files(
        self, project_id: ProjectId
    ) -> AbstractContextManager[Any]:
        """Hold the project's file-exclusivity claim for the ``with`` block.

        Raises ``ProjectInUseError`` when the project is busy — the deletion
        service parks the operation instead of consuming a retry attempt."""
        ...

    def compact_project_storage(self, project_id: ProjectId) -> tuple[int, int]:
        """Rewrite the project's storage to return freed space to the OS.

        File-backed engines (DuckDB) copy into a fresh file and swap under the
        exclusive claim, returning ``(bytes_before, bytes_after)``; a busy
        project raises ``ProjectInUseError``. Engines whose storage reclaims
        space on its own (Postgres autovacuum) return ``(0, 0)`` — nothing to
        do is a valid answer, not an error."""
        ...

    def delete_project_records_if_present(self, project_id: ProjectId) -> bool:
        """Delete every global row for the project. ``True`` if the
        authoritative projects row existed; idempotent."""
        ...

    def remove_project_storage_if_present(self, project_id: ProjectId) -> None:
        """Remove project storage contents, keeping the lease sidecars the
        caller's claim holds. Idempotent."""
        ...

    def remove_project_directory_if_present(self, project_id: ProjectId) -> None:
        """Remove the project directory itself, after the claim is released.
        Idempotent."""
        ...

    def verify_project_absent(self, project_id: ProjectId) -> list[str]:
        """Return human-readable remainders still present (empty = clean)."""
        ...

    def purge_global_state(self) -> None:
        """Delete every global application row (preserving schema + migrations) — the
        online factory reset's logical wipe. Closes cached project backends first.
        Retryable on partial failure. See ``DuckdbBackend.purge_global_state``."""
        ...

    def close_all_project_backends(self) -> None:
        """Close + evict every cached per-project handle, releasing all
        per-project exclusivity (file locks on the embedded engine; a no-op on
        a pooled server backend). Idempotent."""
        ...

    def unit_of_work(self) -> AbstractContextManager[None]:
        """Open an application-level **Unit of Work** over the global DB: writes
        inside the ``with`` block commit together, or roll back on exception
        (DuckDB). See ``ProjectBackend.unit_of_work``."""
        ...
