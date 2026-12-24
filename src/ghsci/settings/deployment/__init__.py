"""DeploymentConfig — Layer A1 (operator-tunable knobs).

Per docs/architecture/04_CONFIGURATION_MANAGEMENT.md. Loaded once at
process start from environment variables via pydantic-settings:
GHSCI_<section>__<field> (prefix GHSCI_, nested delimiter __;
e.g. GHSCI_STORAGE__DATA_DIR).
"""

from ghsci.settings.deployment._shared import (
    _RETIRED_SETTINGS,
    TransportableSecret,
    _drop_retired,
    _empty_str_to_none,
    _serialize_secret,
)
from ghsci.settings.deployment.auth import AuthSettings
from ghsci.settings.deployment.executor import (
    ExecutorSettings,
    LineageSettings,
    LoggingSettings,
    QueueSettings,
)
from ghsci.settings.deployment.mail import MailSettings
from ghsci.settings.deployment.reporting import (
    COPERNICUS_SENTINEL2,
    BasemapSource,
    ReportingSettings,
)
from ghsci.settings.deployment.root import DeploymentConfig
from ghsci.settings.deployment.services import (
    CacheNamespacePolicy,
    CacheSettings,
    EarthEngineSettings,
    GeocodingSettings,
    GtfsSettings,
    MapTileCachePolicy,
    UsgsSettings,
)
from ghsci.settings.deployment.storage import (
    ConnectionPoolSettings,
    SpatialServingSettings,
    StorageSettings,
)
from ghsci.settings.deployment.web import (
    CorsSettings,
    I18nSettings,
    PrivacySettings,
    ServerSettings,
)

__all__ = [
    "AuthSettings",
    "BasemapSource",
    "COPERNICUS_SENTINEL2",
    "CacheNamespacePolicy",
    "CacheSettings",
    "ConnectionPoolSettings",
    "CorsSettings",
    "DeploymentConfig",
    "EarthEngineSettings",
    "ExecutorSettings",
    "GeocodingSettings",
    "GtfsSettings",
    "I18nSettings",
    "LineageSettings",
    "LoggingSettings",
    "MailSettings",
    "MapTileCachePolicy",
    "PrivacySettings",
    "QueueSettings",
    "ReportingSettings",
    "ServerSettings",
    "SpatialServingSettings",
    "StorageSettings",
    "TransportableSecret",
    "UsgsSettings",
    "_RETIRED_SETTINGS",
    "_drop_retired",
    "_empty_str_to_none",
    "_serialize_secret",
]
