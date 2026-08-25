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
from ghsci_server.storage_postgres.ingestion_run import (
    PostgresIngestionRunRepository,
)
from ghsci_server.storage_postgres.observation import (
    PostgresObservationRepository,
)
from ghsci_server.storage_postgres.phase_output_marker import (
    PostgresPhaseOutputMarkerRepository,
)
from ghsci_server.storage_postgres.scenario import PostgresScenarioRepository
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
        self.dataset_preset = RegistryDatasetPresetRepository()
        self.indicator_catalog = PostgresIndicatorCatalogRepository(connections)
        self.source_catalog = PostgresSourceCatalogRepository(connections, project_id)
        self.file_asset = PostgresFileAssetRepository(connections, project_id)
        self.feature_type = PostgresFeatureTypeRepository(connections, project_id)
        self.ingestion_run = PostgresIngestionRunRepository(connections, project_id)
        self.scenario = PostgresScenarioRepository(connections, project_id)
        # Overlay reads need the scenario repository, as on DuckDB.
        self.feature = PostgresFeatureRepository(connections, project_id, self.scenario)
        self.observation = PostgresObservationRepository(
            connections, project_id, self.scenario
        )
        self.feature_relationship = PostgresFeatureRelationshipRepository(
            connections, project_id, self.scenario
        )
        self.phase_output_marker = PostgresPhaseOutputMarkerRepository(
            connections, project_id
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

    ingestion_quarantine = _unbuilt("ingestion_quarantine")
    indicator_result = _unbuilt("indicator_result")
    report_catalog = _unbuilt("report_catalog")
    report_run = _unbuilt("report_run")
    serving = _unbuilt("serving")
    loader_manifest = _unbuilt("loader_manifest")

    def apply_curated_write_batch(self, batch: Any) -> dict[str, list[Any]]:
        from ghsci_server.storage_postgres.backend import NotImplementedTier

        raise NotImplementedTier("the curated write batch")

    def unit_of_work(self) -> AbstractContextManager[None]:
        """The transactional boundary for one loader step — features,
        observations and relationships land together or not at all."""
        return self._connections.unit_of_work()


__all__ = ["PostgresProjectBackend"]
