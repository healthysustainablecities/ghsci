"""SQLite repository adapters for the global control plane."""

from __future__ import annotations

from ghsci.storage.sqlite.repositories.cache_catalog import (
    SqliteCacheCatalogRepository,
)
from ghsci.storage.sqlite.repositories.deletion import (
    SqliteProjectDeletionRepository,
)
from ghsci.storage.sqlite.repositories.identity import SqliteIdentityRepository
from ghsci.storage.sqlite.repositories.incident import SqliteIncidentRepository
from ghsci.storage.sqlite.repositories.isolation import SqliteIsolationRepository
from ghsci.storage.sqlite.repositories.project_config import (
    SqliteProjectConfigRepository,
)
from ghsci.storage.sqlite.repositories.project_layers_manifest import (
    SqliteProjectLayersManifestRepository,
)
from ghsci.storage.sqlite.repositories.project_secret import (
    SqliteProjectSecretRepository,
)
from ghsci.storage.sqlite.repositories.region_thumbnail import (
    SqliteRegionThumbnailRepository,
)
from ghsci.storage.sqlite.repositories.user_usage import (
    SqliteUserStorageUsageRepository,
)
from ghsci.storage.sqlite.repositories.workflow import (
    SqlitePhaseOutputRepository,
    SqliteWorkflowRepository,
)

__all__ = [
    "SqliteCacheCatalogRepository",
    "SqliteIdentityRepository",
    "SqliteIncidentRepository",
    "SqliteIsolationRepository",
    "SqlitePhaseOutputRepository",
    "SqliteProjectConfigRepository",
    "SqliteProjectDeletionRepository",
    "SqliteProjectLayersManifestRepository",
    "SqliteProjectSecretRepository",
    "SqliteRegionThumbnailRepository",
    "SqliteUserStorageUsageRepository",
    "SqliteWorkflowRepository",
]
