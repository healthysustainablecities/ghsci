"""``PostgresProjectBackend`` — a project-scoped view of the shared schema.

Under ADR 0008 D1 there is no per-project database, so this owns no connection,
no file and no lock. It is a `project_id` plus the repositories that carry it,
which is why opening one is free and closing one has nothing to release — both
are meaningfully different from the DuckDB handle, which owns a file lease.

Every port the DuckDB handle exposes is a real repository here; the contract
suite's ``[postgres]`` leg is the completeness check.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from ghsci.storage.errors import PreconditionFailedError
from ghsci.storage.grid_layers import GridLayers
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.feature_relationship import FeatureRelationshipRepository
from ghsci.storage.interfaces.feature_type import FeatureTypeRepository
from ghsci.storage.interfaces.file_asset import FileAssetRepository
from ghsci.storage.interfaces.indicator_catalog import IndicatorCatalogRepository
from ghsci.storage.interfaces.indicator_result import IndicatorResultRepository
from ghsci.storage.interfaces.ingestion_run import IngestionRunRepository
from ghsci.storage.interfaces.loader_manifest import LoaderManifestRepository
from ghsci.storage.interfaces.observation import ObservationRepository
from ghsci.storage.interfaces.phase_output_marker import PhaseOutputMarkerRepository
from ghsci.storage.interfaces.report_run import ReportRunRepository
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.interfaces.serving import ServingRepository
from ghsci.storage.interfaces.source_catalog import SourceCatalogRepository
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._partitions import analyze_project_partition
from ghsci_server.storage_postgres.feature import PostgresFeatureRepository
from ghsci_server.storage_postgres.feature_relationship import (
    PostgresFeatureRelationshipRepository,
)
from ghsci_server.storage_postgres.feature_type import PostgresFeatureTypeRepository
from ghsci_server.storage_postgres.file_asset import PostgresFileAssetRepository
from ghsci_server.storage_postgres.grid_records import PostgresGridRecords
from ghsci_server.storage_postgres.indicator_catalog import (
    PostgresIndicatorCatalogRepository,
)
from ghsci_server.storage_postgres.indicator_result import (
    PostgresIndicatorResultRepository,
)
from ghsci_server.storage_postgres.ingestion_run import (
    PostgresIngestionRunRepository,
)
from ghsci_server.storage_postgres.loader_manifest import (
    PostgresLoaderManifestRepository,
)
from ghsci_server.storage_postgres.observation import (
    PostgresObservationRepository,
)
from ghsci_server.storage_postgres.phase_output_marker import (
    PostgresPhaseOutputMarkerRepository,
)
from ghsci_server.storage_postgres.report_run import PostgresReportRunRepository
from ghsci_server.storage_postgres.scenario import PostgresScenarioRepository
from ghsci_server.storage_postgres.serving import PostgresServingRepository
from ghsci_server.storage_postgres.source_catalog import (
    PostgresSourceCatalogRepository,
)


class PostgresProjectBackend:
    def __init__(
        self,
        connections: PostgresConnections,
        project_id: ProjectId,
        grid_dir: Path | None = None,
    ) -> None:
        self.project_id = project_id
        self._connections = connections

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
        self.loader_manifest: LoaderManifestRepository = (
            PostgresLoaderManifestRepository(connections, project_id)
        )
        self.report_run: ReportRunRepository = PostgresReportRunRepository(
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
        self.grid_layers = GridLayers(
            PostgresGridRecords(connections, project_id), self.feature, grid_dir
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
            connections, project_id, self.indicator_result, self.grid_layers
        )

    @property
    def is_database_invalidated(self) -> bool:
        """Always `False`: the flag reports a DuckDB fatal having corrupted a
        project FILE, and there is no file."""
        return False

    def interrupt_running_statements(self) -> None:
        self._connections.cancel_running()

    def close(self) -> None:
        """Nothing to close. The connections belong to the pool, which belongs
        to the global backend."""

    def apply_curated_write_batch(self, batch: Any) -> Mapping[str, Any]:
        """Features, observations, relationships and grid layers from one loader
        step, applied as one unit.

        The row-form composition is SHARED with the DuckDB backend
        (``ghsci.storage.curated_batch.apply_row_batch``) — the ordering is
        domain logic, not engine tuning, and duplicating it per adapter was
        the drift class the port layer exists to prevent. Columnar batches
        stay adapter-side (their apply IS engine tuning), and this backend
        adds the planner-statistics refresh either way.
        """
        from psycopg.errors import UniqueViolation

        from ghsci.loaders.columnar import ColumnarCuratedBatch
        from ghsci.storage.curated_batch import (
            apply_grid,
            apply_row_batch,
        )
        from ghsci_server.storage_postgres._layer_crs import (
            require_readable_sample_points,
        )
        from ghsci_server.storage_postgres.columnar_apply import apply_columnar_batch

        applied: Mapping[str, Any]
        try:
            with self.unit_of_work():
                with self._connections.connection() as conn:
                    require_readable_sample_points(conn, self.project_id, batch)
                if isinstance(batch, ColumnarCuratedBatch):
                    applied = apply_columnar_batch(self, batch)
                else:
                    applied = apply_row_batch(self, batch)
                applied = apply_grid(self, batch, applied)
        except UniqueViolation as exc:
            # Migration 0016. A partition reports its own index name, so the
            # key in the detail is what identifies the invariant.
            if "cell_key" not in (exc.diag.message_detail or ""):
                raise
            raise PreconditionFailedError(
                "two current grid cells share a cell_key: a second current "
                "copy of the same lattice would count the same people twice",
                context={"detail": exc.diag.message_detail or ""},
            ) from exc
        self._analyze_after_apply()
        return applied

    def _analyze_after_apply(self) -> None:
        """Fresh planner statistics for the tables one apply grows.

        Without this, the map build and indicator reads that follow a load run
        on pre-load statistics until autovacuum's next pass — the measured
        first-tile penalty is ~2000x (23.8 s vs 11 ms on a 200k-feature city).
        Scope refreshes to this project, including under the restricted runtime
        role. An enclosing unit of work owns the final refresh instead.
        """
        if self._connections.in_unit_of_work:
            return
        with self._connections.connection() as conn:
            for table in ("feature", "observation", "feature_relationship"):
                analyze_project_partition(conn, self.project_id, table)

    def unit_of_work(self) -> AbstractContextManager[None]:
        """The transactional boundary for one loader step — features,
        observations and relationships land together or not at all."""
        return self._connections.unit_of_work()


__all__ = ["PostgresProjectBackend"]
