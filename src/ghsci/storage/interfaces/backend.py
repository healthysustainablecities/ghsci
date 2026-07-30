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
from typing import Any, Protocol

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.dataset_preset import DatasetPresetRepository
from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.feature_relationship import (
    FeatureRelationshipRepository,
)
from ghsci.storage.interfaces.feature_type import FeatureTypeRepository
from ghsci.storage.interfaces.file_asset import FileAssetRepository
from ghsci.storage.interfaces.indicator_catalog import IndicatorCatalogRepository
from ghsci.storage.interfaces.indicator_result import IndicatorResultRepository
from ghsci.storage.interfaces.ingestion_quarantine import (
    IngestionQuarantineRepository,
)
from ghsci.storage.interfaces.ingestion_run import IngestionRunRepository
from ghsci.storage.interfaces.observation import ObservationRepository
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    ProjectConfigRepository,
)
from ghsci.storage.interfaces.project_layers_manifest import (
    ProjectLayersManifestRepository,
)
from ghsci.storage.interfaces.report import (
    ReportCatalogRepository,
    ReportRunRepository,
)
from ghsci.storage.interfaces.run import RunProgressWriter, RunRepository, RunRow
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.interfaces.serving import ServingRepository
from ghsci.storage.interfaces.source_catalog import SourceCatalogRepository
from ghsci.storage.interfaces.task import TaskProgressWriter, TaskRepository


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
        """Whether a DuckDB fatal invalidated this project's database.

        A port rather than a raw-connection reach-through, because the caller is
        domain code (loader failure bookkeeping) asking *while handling* the
        original failure — so it must never touch the database or raise."""
        ...

    dataset_preset: DatasetPresetRepository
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


class GlobalBackend(Protocol):
    """Global orchestration handle: the 4 global ports plus project lifecycle
    and the atomic apply-open boundary.

    ``open_apply_atomic`` is the ownership gate (find-in-flight else
    create-snapshot-and-run) folded into one transaction; ``close_project_backend``
    releases a cached per-project handle so the apply subprocess can open the
    project DB exclusively (DuckDB is single-writer-per-file).
    """

    project_config: ProjectConfigRepository
    run: RunRepository
    task: TaskRepository
    project_layers_manifest: ProjectLayersManifestRepository

    def open_project_backend(self, project_id: ProjectId) -> ProjectBackend:
        """Return the per-project handle (cached per project_id)."""
        ...

    def close_project_backend(self, project_id: ProjectId) -> bool:
        """Evict + close a cached per-project handle (release its file lock).
        ``True`` if one was closed; idempotent no-op otherwise."""
        ...

    def open_apply_atomic(
        self,
        project_id: ProjectId,
        config: Any,
        *,
        kind: Any = "apply",
        intent_json: dict[str, Any],
        scenario_id: Any,
        created_by: str,
        code_version: str,
        trace_context: str | None,
    ) -> tuple[RunRow, ConfigSnapshot, bool]:
        """Atomic find-or-(create-snapshot-and-open-run). Returns
        ``(run_row, snapshot, was_opened)``; a 409 in-flight path writes nothing."""
        ...

    def delete_project(self, project_id: ProjectId) -> None: ...
    def reset_project(self, project_id: ProjectId) -> None: ...
    def delete_all_projects(self) -> None: ...
    def delete_indicator_results(self, project_id: ProjectId) -> int: ...
    def delete_all_indicator_results(self) -> int: ...

    def purge_global_state(self) -> None:
        """Delete every global application row (preserving schema + migrations) — the
        online factory reset's logical wipe. Refuses (``ProjectInUseError`` → 409) if a
        run is in flight; closes cached project backends first. Retryable on partial
        failure. See ``DuckdbBackend.purge_global_state``."""
        ...

    def close_all_project_backends(self) -> None:
        """Close + evict every cached per-project handle (release all project-DB file
        locks). Idempotent."""
        ...

    def unit_of_work(self) -> AbstractContextManager[None]:
        """Open an application-level **Unit of Work** over the global DB: writes
        inside the ``with`` block commit together, or roll back on exception
        (DuckDB). See ``ProjectBackend.unit_of_work``."""
        ...
