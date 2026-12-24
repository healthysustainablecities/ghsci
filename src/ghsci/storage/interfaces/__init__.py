"""Repository port Protocols (per docs/architecture/03_STORAGE_ABSTRACTION.md).

The public surface here is the typed contract every backend implements —
DuckDB embedded (v1) and Postgres server (ghsci_server) conform by shape; the
early in-memory adapter was removed (docs/adr/0001), so the contract tier is
what keeps the two real adapters honest.
"""

from ghsci.storage.interfaces.feature import FeatureRepository
from ghsci.storage.interfaces.feature_relationship import FeatureRelationshipRepository
from ghsci.storage.interfaces.feature_type import FeatureTypeRepository
from ghsci.storage.interfaces.file_asset import FileAssetRepository
from ghsci.storage.interfaces.indicator_catalog import IndicatorCatalogRepository
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRepository,
    IndicatorResultRow,
)
from ghsci.storage.interfaces.ingestion_run import IngestionRunRepository
from ghsci.storage.interfaces.observation import (
    ObservationRepository,
    ObservationRow,
    ObservationWrite,
)
from ghsci.storage.interfaces.project_layers_manifest import (
    ProjectLayersManifestRepository,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.interfaces.serving import ServingRepository
from ghsci.storage.interfaces.source_catalog import SourceCatalogRepository

__all__ = [
    "FeatureRelationshipRepository",
    "FeatureRepository",
    "FeatureTypeRepository",
    "FileAssetRepository",
    "IndicatorCatalogRepository",
    "IndicatorResultRepository",
    "IndicatorResultRow",
    "IngestionRunRepository",
    "ObservationRepository",
    "ObservationRow",
    "ObservationWrite",
    "ProjectLayersManifestRepository",
    "ScenarioRepository",
    "ServingRepository",
    "SourceCatalogRepository",
]
