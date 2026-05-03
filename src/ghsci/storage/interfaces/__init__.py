"""Repository port Protocols (per docs/architecture/03_STORAGE_ABSTRACTION.md).

M2 lands the full set; method bodies stay stub
(``NotImplementedError``) until M4 ships the DuckDB adapter. The
public surface here is the typed contract every backend implements.
"""

from ghsci.storage.interfaces.dataset_preset import (
    DatasetPresetRepository,
    DatasetPresetRow,
)
from ghsci.storage.interfaces.feature import (
    FeatureRepository,
    FeatureRow,
    FeatureWrite,
)
from ghsci.storage.interfaces.feature_relationship import (
    FeatureRelationshipRepository,
    RelationshipKind,
    RelationshipMetric,
    RelationshipRow,
    RelationshipWrite,
)
from ghsci.storage.interfaces.feature_type import (
    FeatureTypeRepository,
    FeatureTypeRow,
    GeometryFamily,
)
from ghsci.storage.interfaces.file_asset import (
    FileAssetRepository,
    FileAssetRow,
    FileAssetZone,
)
from ghsci.storage.interfaces.indicator_catalog import (
    AggregationMethod,
    CatalogManifest,
    ComputationKind,
    IndicatorCatalogRepository,
    IndicatorDefinitionRow,
    IndicatorDependencyRow,
    IndicatorInputRow,
    IndicatorStatus,
    InputKind,
)

# (ValueType comes from .observation; see __all__.)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultRepository,
    IndicatorResultRow,
    IndicatorResultSetRow,
    IndicatorRunStatus,
)
from ghsci.storage.interfaces.ingestion_quarantine import (
    IngestionQuarantineRepository,
    QuarantineErrorCode,
    QuarantineRecordKind,
    QuarantineRow,
    QuarantineSummary,
)
from ghsci.storage.interfaces.ingestion_run import (
    IngestionRunRepository,
    IngestionRunRow,
    IngestionStatus,
)
from ghsci.storage.interfaces.observation import (
    ObservationRepository,
    ObservationRow,
    ObservationWrite,
    QualityFlag,
    ValueType,
)
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    DuplicateSnapshotError,
    ProjectConfigRepository,
    ProjectRecord,
    SnapshotSource,
    UnknownProjectError,
    UnknownSnapshotError,
)
from ghsci.storage.interfaces.report import (
    OutputKind,
    ReportCatalogRepository,
    ReportDefinitionRow,
    ReportRunRepository,
    ReportRunRow,
    ReportRunStatus,
)
from ghsci.storage.interfaces.scenario import (
    SCENARIO_CHAIN_MAX_DEPTH,
    DeltaKind,
    Scenario,
    ScenarioDelta,
    ScenarioRepository,
)
from ghsci.storage.interfaces.serving import (
    ServingComparisonRow,
    ServingFeatureRow,
    ServingIndicatorResultRow,
    ServingRepository,
)
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    SourceCatalogRepository,
    StorageType,
    UpdateFrequency,
)

__all__ = [
    "AggregationMethod",
    "CatalogManifest",
    "ComputationKind",
    "ConfigSnapshot",
    "DataSourceRow",
    "DatasetPresetRepository",
    "DatasetPresetRow",
    "DeltaKind",
    "DuplicateSnapshotError",
    "FeatureRelationshipRepository",
    "FeatureRepository",
    "FeatureRow",
    "FeatureTypeRepository",
    "FeatureTypeRow",
    "FeatureWrite",
    "FileAssetRepository",
    "FileAssetRow",
    "FileAssetZone",
    "GeometryFamily",
    "IndicatorCatalogRepository",
    "IndicatorDefinitionRow",
    "IndicatorDependencyRow",
    "IndicatorInputRow",
    "IndicatorResultRepository",
    "IndicatorResultRow",
    "IndicatorResultSetRow",
    "IndicatorRunStatus",
    "IndicatorStatus",
    "IngestionQuarantineRepository",
    "IngestionRunRepository",
    "IngestionRunRow",
    "IngestionStatus",
    "InputKind",
    "IntegrationRole",
    "ObservationRepository",
    "ObservationRow",
    "ObservationWrite",
    "OutputKind",
    "ProjectConfigRepository",
    "ProjectRecord",
    "QualityFlag",
    "QuarantineErrorCode",
    "QuarantineRecordKind",
    "QuarantineRow",
    "QuarantineSummary",
    "RelationshipKind",
    "RelationshipMetric",
    "RelationshipRow",
    "RelationshipWrite",
    "ReportCatalogRepository",
    "ReportDefinitionRow",
    "ReportRunRepository",
    "ReportRunRow",
    "ReportRunStatus",
    "SCENARIO_CHAIN_MAX_DEPTH",
    "Scenario",
    "ScenarioDelta",
    "ScenarioRepository",
    "ServingComparisonRow",
    "ServingFeatureRow",
    "ServingIndicatorResultRow",
    "ServingRepository",
    "SnapshotSource",
    "SourceCatalogRepository",
    "StorageType",
    "UnknownProjectError",
    "UnknownSnapshotError",
    "UpdateFrequency",
    "ValueType",
]
