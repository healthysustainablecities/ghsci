"""Typed configuration models — ``ProjectConfig`` (Layer B).

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md``. Pydantic v2
strict mode (``extra="forbid"``); the same model validates YAML, web
forms, and API payloads.

M1 first slice ships the user-facing surface needed to save intent and
create snapshots. Sub-models for indicators, reports, scenarios, custom
aggregations, custom destinations, and parameter overrides land in
follow-up M1 PRs as their consumers (catalog API, scenario CRUD,
indicator selection UI) come online.
"""

from ghsci.settings.accessibility import (
    PoiConfig,
    SamplePointsConfig,
)
from ghsci.settings.aggregation import (
    AggregationConfig,
    CanonicalGridAggregation,
    NativeGridAggregation,
    RegularGridAggregation,
)
from ghsci.settings.deployment import DeploymentConfig
from ghsci.settings.indicators import IndicatorSettings
from ghsci.settings.metadata import DatasetMetadata, DateRange
from ghsci.settings.project_config import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    ProjectDocumentation,
)
from ghsci.settings.region import (
    RegionDefinition,
    RegionFromBounds,
    RegionFromFile,
    RegionFromGeoJSON,
    RegionFromPlace,
    RegionFromWKT,
)
from ghsci.settings.sources import ProjectSources, SourceSelection
from ghsci.settings.street_network import StreetNetworkConfig

__all__ = [
    "AggregationConfig",
    "CRSReference",
    "CanonicalGridAggregation",
    "CountryReference",
    "NativeGridAggregation",
    "RegularGridAggregation",
    "DatasetMetadata",
    "DateRange",
    "DeploymentConfig",
    "IndicatorSettings",
    "PoiConfig",
    "ProjectConfig",
    "ProjectDocumentation",
    "ProjectSources",
    "SamplePointsConfig",
    "StreetNetworkConfig",
    "RegionDefinition",
    "RegionFromBounds",
    "RegionFromFile",
    "RegionFromGeoJSON",
    "RegionFromPlace",
    "RegionFromWKT",
    "SourceSelection",
]
