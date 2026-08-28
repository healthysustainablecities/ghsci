"""``PostgresProjectBackend`` — a project-scoped view of the shared schema.

Under ADR 0008 D1 there is no per-project database, so this owns no connection,
no file and no lock. It is a `project_id` plus the repositories that carry it,
which is why opening one is free and closing one has nothing to release — both
are meaningfully different from the DuckDB handle, which owns a file lease.

Built in slices. The repositories that exist are attributes; the rest are
properties that raise `NotImplementedTier`, and the contract harness turns that
into a skip naming the missing slice.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any

from ghsci.storage.catalog_registry import RegistryDatasetPresetRepository
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.dataset_preset import DatasetPresetRepository
from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.feature_relationship import FeatureRelationshipRepository
from ghsci.storage.interfaces.feature_type import FeatureTypeRepository
from ghsci.storage.interfaces.file_asset import FileAssetRepository
from ghsci.storage.interfaces.indicator_catalog import IndicatorCatalogRepository
from ghsci.storage.interfaces.indicator_result import IndicatorResultRepository
from ghsci.storage.interfaces.ingestion_quarantine import (
    IngestionQuarantineRepository,
)
from ghsci.storage.interfaces.ingestion_run import IngestionRunRepository
from ghsci.storage.interfaces.observation import ObservationRepository
from ghsci.storage.interfaces.phase_output_marker import PhaseOutputMarkerRepository
from ghsci.storage.interfaces.report import (
    ReportCatalogRepository,
    ReportRunRepository,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.interfaces.serving import ServingRepository
from ghsci.storage.interfaces.source_catalog import SourceCatalogRepository
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres.feature import PostgresFeatureRepository
from ghsci_server.storage_postgres.feature_relationship import (
    PostgresFeatureRelationshipRepository,
)
from ghsci_server.storage_postgres.feature_type import PostgresFeatureTypeRepository
from ghsci_server.storage_postgres.file_asset import PostgresFileAssetRepository
from ghsci_server.storage_postgres.indicator_catalog import (
    PostgresIndicatorCatalogRepository,
)
from ghsci_server.storage_postgres.indicator_result import (
    PostgresIndicatorResultRepository,
)
from ghsci_server.storage_postgres.ingestion_quarantine import (
    PostgresIngestionQuarantineRepository,
)
from ghsci_server.storage_postgres.ingestion_run import (
    PostgresIngestionRunRepository,
)
from ghsci_server.storage_postgres.observation import (
    PostgresObservationRepository,
)
from ghsci_server.storage_postgres.phase_output_marker import (
    PostgresPhaseOutputMarkerRepository,
)
from ghsci_server.storage_postgres.report import (
    PostgresReportCatalogRepository,
    PostgresReportRunRepository,
)
from ghsci_server.storage_postgres.scenario import PostgresScenarioRepository
from ghsci_server.storage_postgres.serving import PostgresServingRepository
from ghsci_server.storage_postgres.source_catalog import (
    PostgresSourceCatalogRepository,
)


def _unbuilt(name: str) -> property:
    """A port slice that does not exist yet, as a property rather than a missing
    attribute — so asking for it says which slice, instead of AttributeError."""

    def fail(self: PostgresProjectBackend) -> Any:
        from ghsci_server.storage_postgres.backend import NotImplementedTier

        raise NotImplementedTier(f"the {name} repository")

    return property(fail)


class PostgresProjectBackend:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self.project_id = project_id
        self._connections = connections

        # dataset_preset reads the in-process registry on every backend: the
        # presets are Layer A reference data derived from code, not project data.
        # The baseline notes the catalog.dataset_preset table is "reserved for
        # the future PostgreSQL backend" — it exists in the schema, and this
        # adapter still does not use it, because a table that duplicates the
        # registry would be a second source of truth for the same values.
        self.dataset_preset: DatasetPresetRepository = RegistryDatasetPresetRepository()
        self.indicator_catalog: IndicatorCatalogRepository = (
            PostgresIndicatorCatalogRepository(connections)
        )
        self.source_catalog: SourceCatalogRepository = PostgresSourceCatalogRepository(
            connections, project_id
        )
        self.file_asset: FileAssetRepository = PostgresFileAssetRepository(
            connections, project_id
        )
        self.feature_type: FeatureTypeRepository = PostgresFeatureTypeRepository(
            connections, project_id
        )
        self.ingestion_run: IngestionRunRepository = PostgresIngestionRunRepository(
            connections, project_id
        )
        self.scenario: ScenarioRepository = PostgresScenarioRepository(
            connections, project_id
        )
        # Overlay reads need the scenario repository, as on DuckDB.
        self.feature: FeatureRepository = PostgresFeatureRepository(
            connections, project_id, self.scenario
        )
        self.observation: ObservationRepository = PostgresObservationRepository(
            connections, project_id, self.scenario
        )
        self.feature_relationship: FeatureRelationshipRepository = (
            PostgresFeatureRelationshipRepository(
                connections, project_id, self.scenario
            )
        )
        self.phase_output_marker: PhaseOutputMarkerRepository = (
            PostgresPhaseOutputMarkerRepository(connections, project_id)
        )
        self.indicator_result: IndicatorResultRepository = (
            PostgresIndicatorResultRepository(connections, project_id)
        )
        self.serving: ServingRepository = PostgresServingRepository(
            connections, project_id, feature_repo=self.feature
        )
        self.report_catalog: ReportCatalogRepository = PostgresReportCatalogRepository(
            connections
        )
        self.report_run: ReportRunRepository = PostgresReportRunRepository(
            connections, project_id
        )
        self.ingestion_quarantine: IngestionQuarantineRepository = (
            PostgresIngestionQuarantineRepository(connections, project_id)
        )

    @property
    def is_database_invalidated(self) -> bool:
        """Always `False`: the flag reports a DuckDB fatal having corrupted a
        project FILE, and there is no file."""
        return False

    def close(self) -> None:
        """Nothing to close. The connections belong to the pool, which belongs
        to the global backend."""

    # -- not yet built ------------------------------------------------

    loader_manifest = _unbuilt("loader_manifest")

    def apply_curated_write_batch(self, batch: Any) -> dict[str, list[Any]]:
        """Features, observations and relationships from one loader step, applied
        as one unit.

        The composition is identical to the DuckDB backend's, and deliberately
        so: the ordering is domain logic, not engine tuning. Features first, then
        the two retire-orphans sweeps, then the dependent rows — because an
        observation or edge whose feature was just retired must not outlive it,
        and the sweeps can only see which features survived after they are
        written. The resolver maps a batch's PROVISIONAL feature ids to the ids
        actually persisted, so dependent rows point at the right rows even when
        a feature was replaced under a fresh id.

        `unit_of_work` is what makes it one transaction, and each repository
        keeps its own `conn.transaction()` inside it as a savepoint.
        """
        from ghsci.loaders.columnar import ColumnarCuratedBatch

        if isinstance(batch, ColumnarCuratedBatch):
            from ghsci_server.storage_postgres.columnar_apply import (
                apply_columnar_batch,
            )

            applied = apply_columnar_batch(self, batch)
            self._analyze_after_apply()
            return applied

        from ghsci.storage._batch_resolver import (
            build_feature_reference_map,
            resolve_observation_writes,
            resolve_relationship_writes,
        )

        with self.unit_of_work():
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
        applied = {
            "features": features,
            "observations": observations,
            "relationships": relationships,
        }
        self._analyze_after_apply()
        return applied

    def _analyze_after_apply(self) -> None:
        """Fresh planner statistics for the tables one apply grows.

        Without this, the map build and indicator reads that follow a load run
        on pre-load statistics until autovacuum's next pass — the measured
        first-tile penalty is ~2000x (23.8 s vs 11 ms on a 200k-feature city).
        A no-op inside an enclosing unit of work; see
        ``PostgresConnections.analyze``.
        """
        self._connections.analyze(("feature", "observation", "feature_relationship"))

    def unit_of_work(self) -> AbstractContextManager[None]:
        """The transactional boundary for one loader step — features,
        observations and relationships land together or not at all."""
        return self._connections.unit_of_work()


__all__ = ["PostgresProjectBackend"]
