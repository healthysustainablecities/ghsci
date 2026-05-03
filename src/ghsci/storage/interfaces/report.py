"""``ReportCatalogRepository`` + ``ReportRunRepository``.

Synced from the Python ``@report`` registry (M12); the ports ship in
M2 so the API surface and the orchestrator have a typed contract to
build against.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    ConfigSnapshotId,
    FileAssetId,
    IndicatorResultSetId,
    ProjectId,
    ReportRunId,
    TaskId,
)

OutputKind = Literal["pdf", "html", "png", "svg", "csv", "json"]
ReportRunStatus = Literal["running", "succeeded", "failed", "cancelled"]


class ReportDefinitionRow(BaseModel):
    """One row from ``curated.report_definition``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    name: str
    category: str | None = None
    output_kind: OutputKind
    languages_supported: list[str] = []
    inputs_json: dict[str, Any] = {}
    parameters_json: dict[str, Any] = {}
    metadata_json: dict[str, Any] = {}
    synced_at: datetime


class ReportRunRow(BaseModel):
    """One row from ``curated.report_run``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: ReportRunId
    report_slug: str
    project_id: ProjectId
    task_id: TaskId
    config_snapshot_id: ConfigSnapshotId
    language: str
    parameters_json: dict[str, Any] = {}
    sources_json: dict[str, Any] = {}
    indicator_result_set_ids: list[IndicatorResultSetId] = []
    output_asset_id: FileAssetId | None = None
    status: ReportRunStatus
    error: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class ReportCatalogRepository(Protocol):
    """Catalog-sync surface for ``@report`` definitions."""

    def sync(self, definitions: list[ReportDefinitionRow]) -> None:
        """Idempotent upsert. Partial failure raises ``CatalogSyncError``."""

    def list_active(self) -> list[ReportDefinitionRow]:
        """All registered report definitions, slug-ordered."""

    def get(self, slug: str) -> ReportDefinitionRow:
        """Single-report detail. Raises ``NotFoundError``."""


class ReportRunRepository(Protocol):
    """Lifecycle + lookups for ``curated.report_run``."""

    def open_report_run(
        self,
        *,
        report_slug: str,
        project_id: ProjectId,
        task_id: TaskId,
        config_snapshot_id: ConfigSnapshotId,
        language: str,
        parameters_json: dict[str, Any],
        sources_json: dict[str, Any] | None = None,
        indicator_result_set_ids: list[IndicatorResultSetId] | None = None,
    ) -> ReportRunRow:
        """Reserve a ``running`` report-run row."""

    def complete_report_run(
        self,
        run_id: ReportRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        output_asset_id: FileAssetId | None = None,
        error: str | None = None,
    ) -> ReportRunRow:
        """Atomic transition out of ``running``."""

    def get(self, run_id: ReportRunId) -> ReportRunRow:
        """Single-row fetch. Raises ``NotFoundError``."""

    def list_for_project(
        self, project_id: ProjectId, *, language: str | None = None
    ) -> list[ReportRunRow]:
        """All report runs for one project, newest-first."""


__all__ = [
    "OutputKind",
    "ReportCatalogRepository",
    "ReportDefinitionRow",
    "ReportRunRepository",
    "ReportRunRow",
    "ReportRunStatus",
]
