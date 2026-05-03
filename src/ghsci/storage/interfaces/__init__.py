"""Repository port Protocols (per docs/architecture/03_STORAGE_ABSTRACTION.md).

M2 lands the full set; method bodies stay stub
(``NotImplementedError``) until M4 ships the DuckDB adapter. The
public surface here is the typed contract every backend implements.
"""

from ghsci.storage.interfaces.dataset_preset import (
    DatasetPresetRepository,
    DatasetPresetRow,
)
from ghsci.storage.interfaces.file_asset import (
    FileAssetRepository,
    FileAssetRow,
    FileAssetZone,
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
from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    DuplicateSnapshotError,
    ProjectConfigRepository,
    ProjectRecord,
    SnapshotSource,
    UnknownProjectError,
    UnknownSnapshotError,
)
from ghsci.storage.interfaces.source_catalog import (
    DataSourceRow,
    IntegrationRole,
    SourceCatalogRepository,
    StorageType,
    UpdateFrequency,
)

__all__ = [
    "ConfigSnapshot",
    "DataSourceRow",
    "DatasetPresetRepository",
    "DatasetPresetRow",
    "DuplicateSnapshotError",
    "FileAssetRepository",
    "FileAssetRow",
    "FileAssetZone",
    "IngestionQuarantineRepository",
    "IngestionRunRepository",
    "IngestionRunRow",
    "IngestionStatus",
    "IntegrationRole",
    "ProjectConfigRepository",
    "ProjectRecord",
    "QuarantineErrorCode",
    "QuarantineRecordKind",
    "QuarantineRow",
    "QuarantineSummary",
    "SnapshotSource",
    "SourceCatalogRepository",
    "StorageType",
    "UnknownProjectError",
    "UnknownSnapshotError",
    "UpdateFrequency",
]
