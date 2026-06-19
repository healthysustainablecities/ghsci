"""In-memory backend handles.

The architecture (``02_DATABASE_ARCHITECTURE.md`` and
``03_STORAGE_ABSTRACTION.md``) splits the v1 storage surface into
two tiers:

- **Global tier** — projects, project_config_snapshot, runs, tasks.
  One instance per process.
- **Per-project tier** — every ``catalog.*`` / ``curated.*`` /
  ``serving.*`` table lives in its own per-project DB file. The
  storage manager hands out a project-scoped handle keyed by
  ``project_id``.

As of M4 slice 7 every per-project port has a real adapter on both
the in-memory and DuckDB backends. The DuckDB backend creates one
DuckDB file per project under ``data/projects/<project_id>/project.duckdb``.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Any

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectInUseError
from ghsci.storage.memory.dataset_preset import InMemoryDatasetPresetRepository
from ghsci.storage.memory.feature import InMemoryFeatureRepository
from ghsci.storage.memory.feature_relationship import (
    InMemoryFeatureRelationshipRepository,
)
from ghsci.storage.memory.feature_type import InMemoryFeatureTypeRepository
from ghsci.storage.memory.file_asset import InMemoryFileAssetRepository
from ghsci.storage.memory.indicator_catalog import (
    InMemoryIndicatorCatalogRepository,
)
from ghsci.storage.memory.indicator_result import InMemoryIndicatorResultRepository
from ghsci.storage.memory.ingestion_quarantine import (
    InMemoryIngestionQuarantineRepository,
)
from ghsci.storage.memory.ingestion_run import InMemoryIngestionRunRepository
from ghsci.storage.memory.observation import InMemoryObservationRepository
from ghsci.storage.memory.project_config import InMemoryProjectConfigRepository
from ghsci.storage.memory.project_layers_manifest import (
    InMemoryProjectLayersManifestRepository,
)
from ghsci.storage.memory.report import (
    InMemoryReportCatalogRepository,
    InMemoryReportRunRepository,
)
from ghsci.storage.memory.run import InMemoryRunRepository
from ghsci.storage.memory.scenario import InMemoryScenarioRepository
from ghsci.storage.memory.serving import InMemoryServingRepository
from ghsci.storage.memory.source_catalog import InMemorySourceCatalogRepository
from ghsci.storage.memory.task import InMemoryTaskRepository

# Per-project ports listed in 03_STORAGE_ABSTRACTION.md "Repository
# ports". These all live behind the per-project backend handle.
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
)

_GLOBAL_PORT_NAMES: tuple[str, ...] = (
    "project_config",
    "run",
    "task",
    "project_layers_manifest",
)


class MemoryProjectBackend:
    """Per-project in-memory handle (all 15 ports real as of M4 slice 7)."""

    def __init__(self, project_id: ProjectId) -> None:
        self.project_id: ProjectId = project_id
        self.dataset_preset: Any = InMemoryDatasetPresetRepository()
        self.source_catalog: Any = InMemorySourceCatalogRepository()
        self.ingestion_run: Any = InMemoryIngestionRunRepository()
        self.ingestion_quarantine: Any = InMemoryIngestionQuarantineRepository()
        self.file_asset: Any = InMemoryFileAssetRepository()
        self.feature_type: Any = InMemoryFeatureTypeRepository()
        self.scenario: Any = InMemoryScenarioRepository()
        # Feature/Observation/FeatureRelationship overlay reads need
        # ScenarioRepository; pass it in so scenario_id reads work.
        self.feature: Any = InMemoryFeatureRepository(self.scenario)
        self.feature_relationship: Any = InMemoryFeatureRelationshipRepository()
        self.feature_relationship._bind_scenarios(self.scenario)  # noqa: SLF001
        self.feature_relationship._bind_features(self.feature)  # noqa: SLF001
        self.observation: Any = InMemoryObservationRepository(self.scenario)
        self.observation._bind_features(self.feature)  # noqa: SLF001
        self.indicator_catalog: Any = InMemoryIndicatorCatalogRepository()
        self.indicator_result: Any = InMemoryIndicatorResultRepository(
            self.scenario,
            features=self.feature,
            relationships=self.feature_relationship,
        )
        # Slice 3: weighted-mean aggregate-pushdown needs observation
        # lookups for the per-feature weights (population_total).
        self.indicator_result._observation_repo = self.observation  # noqa: SLF001
        self.report_catalog: Any = InMemoryReportCatalogRepository()
        self.report_run: Any = InMemoryReportRunRepository()
        self.serving: Any = InMemoryServingRepository(
            feature_repo=self.feature,
            observation_repo=self.observation,
            indicator_result_repo=self.indicator_result,
        )

    def apply_curated_write_batch(self, batch: Any) -> dict[str, list[Any]]:
        """Apply a ``CuratedWriteBatch``.

        Memory backend has no transactional rollback (per
        ``src/ghsci/storage/memory/__init__.py`` docstring), so this
        is a sequential apply. The DuckDB equivalent wraps the three
        calls in one ``atomic()`` block.
        """
        from ghsci.storage._batch_resolver import (
            build_feature_reference_map,
            resolve_observation_writes,
            resolve_relationship_writes,
        )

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
        """No-op Unit of Work: the in-memory backend mutates dicts
        (statement-atomic in CPython) and has no rollback — it provides grouping
        semantics only, not atomicity (the asymmetry with the DuckDB adapter is
        documented in ``storage/memory/__init__.py``). Present so application
        code opens a Unit of Work uniformly across backends."""
        return nullcontext()

    @classmethod
    def port_names(cls) -> tuple[str, ...]:
        """v1 per-project port inventory."""
        return _PROJECT_PORT_NAMES


class MemoryBackend:
    """Global-tier in-memory handle.

    Exposes the global ports (``project_config``) directly and hands
    out per-project ports via ``open_project_backend(project_id)``.
    """

    def __init__(self, *, reconcile_orphaned_at_startup: bool = True) -> None:
        """``reconcile_orphaned_at_startup`` (default True) gates the
        per-project ingestion_run reconciliation that fires on first
        ``open_project_backend``. Mirrors the same-named setting on
        ``DeploymentConfig.executor`` so multi-worker / shared-
        backend setups can opt out at both tiers (Codex M6 review
        #10 caught the per-project tier still firing
        unconditionally)."""
        self.project_config: Any = InMemoryProjectConfigRepository()
        self.run: Any = InMemoryRunRepository()
        self.task: Any = InMemoryTaskRepository()
        self.project_layers_manifest: Any = InMemoryProjectLayersManifestRepository()
        # App-layer FK: tasks.run_id → runs.id (FK was dropped in
        # migration 0002 for DuckDB; mirror the validation here).
        self.task._bind_runs(self.run)  # noqa: SLF001
        self._project_backends: dict[ProjectId, MemoryProjectBackend] = {}
        self._reconcile_at_startup: bool = reconcile_orphaned_at_startup

    def open_project_backend(self, project_id: ProjectId) -> MemoryProjectBackend:
        """Return a project-scoped backend.

        Cached per ``project_id`` to mirror the DuckDB adapter's
        single-writer-per-project semantics. Multiple calls with the
        same ``project_id`` return the same instance, so writes from
        one call are visible to subsequent calls.
        """

        cached = self._project_backends.get(project_id)
        if cached is not None:
            return cached
        backend = MemoryProjectBackend(project_id)
        # Per-project ingestion_run reconciliation gated on the same
        # ``reconcile_orphaned_at_startup`` knob the global tier
        # uses. Codex M6 review #10 caught the per-project pass
        # firing unconditionally — multi-worker deployments now
        # opt out at both tiers consistently.
        if self._reconcile_at_startup:
            backend.ingestion_run.reconcile_orphaned()
            backend.indicator_result.reconcile_orphaned()
        self._project_backends[project_id] = backend
        return backend

    def close_project_backend(self, project_id: ProjectId) -> bool:
        """No-op for the in-memory backend: there is no connection or file lock
        to release — the project's data lives in the cached handle's dicts and
        MUST persist across opens (the in-memory backend IS the database). Exists
        only so this backend satisfies the ``GlobalBackend`` protocol alongside
        ``DuckdbBackend.close_project_backend``; always returns ``False``
        (nothing was closed). The memory backend is only ever used in-process
        (no subprocess apply), so this is never called in practice."""
        return False

    def unit_of_work(self) -> AbstractContextManager[None]:
        """No-op Unit of Work for the global tier (see
        ``MemoryProjectBackend.unit_of_work``)."""
        return nullcontext()

    def delete_project(self, project_id: ProjectId) -> None:
        """Delete a project: global rows (tasks → runs → snapshots → project)
        + drop the cached per-project backend. Mirrors the DuckDB adapter
        (minus filesystem). Raises ``UnknownProjectError`` (404) if absent,
        ``ProjectInUseError`` (409) if a run is in flight."""
        self.project_config.get_project(project_id)  # → UnknownProjectError if absent
        if self.run.find_in_flight(project_id, None) is not None:
            raise ProjectInUseError(str(project_id))
        self.task.delete_for_project(project_id)
        self.run.delete_for_project(project_id)
        self.project_layers_manifest.delete(project_id)
        self.project_config.delete_project(project_id)
        self._project_backends.pop(project_id, None)

    def reset_project(self, project_id: ProjectId) -> None:
        """Wipe a project's DATA but KEEP its identity (projects row + draft +
        snapshots). Deletes the project's runs+tasks and drops the cached
        per-project backend — a fresh empty one is created on next open
        (clears features/observations/results/relationships). Mirrors the
        DuckDB adapter minus the filesystem. Raises ``UnknownProjectError``
        (404) if absent, ``ProjectInUseError`` (409) if a run is in flight."""
        self.project_config.get_project(project_id)  # → UnknownProjectError if absent
        if self.run.find_in_flight(project_id, None) is not None:
            raise ProjectInUseError(str(project_id))
        self.task.delete_for_project(project_id)
        self.run.delete_for_project(project_id)
        self.project_layers_manifest.delete(project_id)
        self._project_backends.pop(project_id, None)

    def delete_all_projects(self) -> None:
        """Delete every project (loops ``delete_project``). Refuses with
        ``ProjectInUseError`` (409) if ANY run is in flight. Idempotent —
        safe to re-run. Mirrors the DuckDB adapter minus the filesystem."""
        inflight = self.run.find_any_in_flight()
        if inflight is not None:
            raise ProjectInUseError(str(inflight.project_id))
        for record in self.project_config.list_projects():
            self.delete_project(record.id)

    def delete_indicator_results(self, project_id: ProjectId) -> int:
        """Delete every indicator result for one project (features + config kept).
        Raises ``UnknownProjectError`` (404); ``ProjectInUseError`` (409) if a run
        is in flight. Returns the result-set count removed; 0 when the project's
        backend was never materialized. Mirrors the DuckDB adapter."""
        self.project_config.get_project(project_id)  # → UnknownProjectError (404)
        if self.run.find_in_flight(project_id, None) is not None:
            raise ProjectInUseError(str(project_id))
        pb = self._project_backends.get(project_id)
        return int(pb.indicator_result.delete_all()) if pb is not None else 0

    def delete_all_indicator_results(self) -> int:
        """Delete indicator results across ALL projects. Refuses with
        ``ProjectInUseError`` (409) if ANY run is in flight. Skips
        never-materialized projects. Idempotent. Mirrors the DuckDB adapter."""
        inflight = self.run.find_any_in_flight()
        if inflight is not None:
            raise ProjectInUseError(str(inflight.project_id))
        total = 0
        for record in self.project_config.list_projects():
            pb = self._project_backends.get(record.id)
            if pb is not None:
                total += int(pb.indicator_result.delete_all())
        return total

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
    ) -> tuple[Any, Any, bool]:
        """Atomic find-or-create-snapshot-and-run. Mirrors
        ``DuckdbBackend.open_apply_atomic`` (Codex M6 review #23):
        the gate must reject without inserting a snapshot when an
        in-flight run already exists, otherwise race-losers
        accumulate snapshot rows for configs they never owned."""
        from ghsci.storage.interfaces.project_config import UnknownProjectError

        with self.run._lock:  # noqa: SLF001 — share the gate's lock
            existing = self.run._find_in_flight_locked(  # noqa: SLF001
                project_id, scenario_id
            )
            if existing is not None:
                existing_snap = self.project_config.get_snapshot(
                    existing.config_snapshot_id
                )
                return existing, existing_snap, False
            # Codex M6 review #25: project-row insert moved INSIDE
            # the gate so race-losers cannot mutate project intent
            # before learning they lost.
            try:
                self.project_config.get_project(project_id)
            except UnknownProjectError:
                self.project_config.save_intent(project_id, config)
            snapshot = self.project_config.create_snapshot(
                project_id, config, source="api", code_version=code_version
            )
            run_row = self.run.open_run(
                project_id=project_id,
                config_snapshot_id=snapshot.id,
                kind=kind,
                intent_json=intent_json,
                scenario_id=scenario_id,
                created_by=created_by,
                code_version=code_version,
                trace_context=trace_context,
            )
        return run_row, snapshot, True

    @classmethod
    def port_names(cls) -> tuple[str, ...]:
        """v1 global port inventory."""
        return _GLOBAL_PORT_NAMES
