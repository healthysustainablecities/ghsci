"""In-memory ``ReportCatalogRepository`` + ``ReportRunRepository``.

Per ``docs/architecture/13_REPORTS.md``. Catalog sync is dict
replacement; report runs are tracked by id.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FileAssetId,
    IndicatorResultSetId,
    ReportRunId,
    TaskId,
)
from ghsci.storage.interfaces.report import (
    ReportDefinitionRow,
    ReportRunRow,
)


class InMemoryReportCatalogRepository:
    def __init__(self) -> None:
        self._defs: dict[str, ReportDefinitionRow] = {}

    def sync(self, definitions: list[ReportDefinitionRow]) -> None:
        # Upsert. Definitions whose slug is missing from the new
        # manifest are left in place — they may still be referenced
        # by report_run rows from prior runs (parity with the DuckDB
        # adapter; see that module).
        for d in definitions:
            self._defs[d.slug] = d

    def list_active(self) -> list[ReportDefinitionRow]:
        return sorted(self._defs.values(), key=lambda d: d.slug)

    def get(self, slug: str) -> ReportDefinitionRow:
        try:
            return self._defs[slug]
        except KeyError as exc:
            raise NotFoundError(slug) from exc


class InMemoryReportRunRepository:
    def __init__(self) -> None:
        self._runs: dict[ReportRunId, ReportRunRow] = {}

    def open_report_run(
        self,
        *,
        report_slug: str,
        task_id: TaskId,
        config_snapshot_id: ConfigSnapshotId,
        language: str,
        parameters_json: dict[str, Any],
        sources_json: dict[str, Any] | None = None,
        indicator_result_set_ids: list[IndicatorResultSetId] | None = None,
    ) -> ReportRunRow:
        new_row = ReportRunRow(
            id=ReportRunId(uuid4()),
            report_slug=report_slug,
            task_id=task_id,
            config_snapshot_id=config_snapshot_id,
            language=language,
            parameters_json=dict(parameters_json or {}),
            sources_json=dict(sources_json or {}),
            indicator_result_set_ids=list(indicator_result_set_ids or []),
            status="running",
            started_at=datetime.now(UTC),
        )
        self._runs[new_row.id] = new_row
        return new_row

    def complete_report_run(
        self,
        run_id: ReportRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        output_asset_id: FileAssetId | None = None,
        error: str | None = None,
    ) -> ReportRunRow:
        existing = self._runs.get(run_id)
        if existing is None:
            raise NotFoundError(str(run_id))
        updated = existing.model_copy(
            update={
                "status": status,
                "completed_at": completed_at,
                "output_asset_id": output_asset_id,
                "error": error,
            }
        )
        self._runs[run_id] = updated
        return updated

    def get(self, run_id: ReportRunId) -> ReportRunRow:
        try:
            return self._runs[run_id]
        except KeyError as exc:
            raise NotFoundError(str(run_id)) from exc

    def list_runs(self, *, language: str | None = None) -> list[ReportRunRow]:
        rows = list(self._runs.values())
        if language is not None:
            rows = [r for r in rows if r.language == language]
        return sorted(rows, key=lambda r: r.started_at, reverse=True)


__all__ = [
    "InMemoryReportCatalogRepository",
    "InMemoryReportRunRepository",
]
