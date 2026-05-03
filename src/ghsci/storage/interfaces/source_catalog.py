"""``SourceCatalogRepository`` — ``catalog.data_source``.

Per-project registered data sources with structured citation /
attribution / coverage / provenance metadata that reports read
directly. Three orthogonal column groups (citation, coverage,
provenance) per ``06_CANONICAL_DATA_MODEL.md``.

Uniqueness is `(slot_name, upstream_version)` within a project DB so
two GTFS feeds at the same upstream_version (`gtfs.0`, `gtfs.1`) do
not collide.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, HttpUrl

from ghsci.storage.ids import DataSourceId, ProjectId

StorageType = Literal["raster", "vector", "tabular", "network", "gtfs"]
IntegrationRole = Literal[
    "population", "osm", "gtfs", "urban_region", "reference_benchmark", "custom"
]
UpdateFrequency = Literal[
    "continuous", "daily", "weekly", "monthly", "annual", "irregular", "static"
]


class DataSourceRow(BaseModel):
    """One row from ``catalog.data_source``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: DataSourceId
    project_id: ProjectId
    slot_name: str
    provider: str
    storage_type: StorageType
    integration_role: IntegrationRole
    loader: str
    preset_id: str | None = None

    # Citation block (NOT NULL at the DB level after first apply).
    title: str
    short_name: str | None = None
    citations_json: list[str] = []
    attribution: str
    license: str
    methodology_url: HttpUrl | None = None

    # Coverage.
    coverage_temporal_from: date | None = None
    coverage_temporal_to: date | None = None
    coverage_spatial: str | None = None

    # Provenance (filled at first fetch).
    upstream_version: str | None = None
    last_known_upstream_version: str | None = None
    retrieved_at: datetime | None = None
    source_url: HttpUrl | None = None
    storage_uri: str | None = None
    expected_update_frequency: UpdateFrequency | None = None

    notes_json: dict[str, Any] = {}

    created_at: datetime


class SourceCatalogRepository(Protocol):
    """Operation-shaped repository for ``catalog.data_source``."""

    def register_or_get_source(
        self,
        *,
        project_id: ProjectId,
        slot_name: str,
        provider: str,
        storage_type: StorageType,
        integration_role: IntegrationRole,
        loader: str,
        upstream_version: str | None,
        preset_id: str | None = None,
        citation: dict[str, Any],
        coverage: dict[str, Any] | None = None,
        provenance: dict[str, Any] | None = None,
    ) -> DataSourceRow:
        """Idempotent upsert keyed by ``(project_id, slot_name, upstream_version)``.

        ``citation`` carries the four required fields (``title``,
        ``citations``, ``attribution``, ``license``); resolution-time
        validation in ``ghsci.catalog.resolution`` already guarantees
        these are non-null before this method is called.
        """

    def get(self, source_id: DataSourceId) -> DataSourceRow:
        """Single-row fetch. Raises ``NotFoundError``."""

    def list_by_project(self, project_id: ProjectId) -> list[DataSourceRow]:
        """All sources registered for one project."""

    def update_provenance(
        self,
        source_id: DataSourceId,
        *,
        upstream_version: str | None = None,
        last_known_upstream_version: str | None = None,
        retrieved_at: datetime | None = None,
        source_url: HttpUrl | None = None,
        storage_uri: str | None = None,
    ) -> DataSourceRow:
        """Patch the fetch-time provenance columns after a successful run."""


__all__ = [
    "DataSourceRow",
    "IntegrationRole",
    "SourceCatalogRepository",
    "StorageType",
    "UpdateFrequency",
]
