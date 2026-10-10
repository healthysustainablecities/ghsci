"""The reports a project has rendered (migration 0008).

``report_definition`` names a kind of report (``spatial``); ``report_run`` is
one rendering of it in one language: which task made it, from which config
snapshot and indicator result sets, and the file it produced (a
``catalog.file_asset`` row, zone ``report``). The report phase writes a run as
``running`` before it renders and settles it afterwards; the API lists the
succeeded ones.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal

import duckdb
from pydantic import BaseModel, ConfigDict

from ghsci.storage.duckdb._shared import (
    aware,
    fetch_all_dicts,
    fetch_one_dict,
    json_field,
)

ReportRunStatus = Literal["running", "succeeded", "failed", "cancelled"]


class ReportRun(BaseModel):
    """One rendering of a report in one language."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    report_slug: str
    task_run_id: str
    config_snapshot_id: str
    language: str
    status: ReportRunStatus
    started_at: datetime
    parameters_json: dict[str, Any] = {}
    """How it was made: the template, the data generation, the revision."""
    sources_json: dict[str, Any] = {}
    """What it was made from, beyond the results (e.g. the frozen imagery)."""
    indicator_result_set_ids: list[str] = []
    output_asset_id: str | None = None
    error: str | None = None
    completed_at: datetime | None = None


_COLUMNS = (
    "id, report_slug, task_run_id, config_snapshot_id, language, parameters_json, "
    "sources_json, indicator_result_set_ids, output_asset_id, status, error, "
    "started_at, completed_at"
)


class DuckdbReportRunRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def ensure_definition(self, slug: str, name: str, languages: list[str]) -> None:
        """Register the report kind (a run's ``report_slug`` must name one)."""
        self._con.execute(
            "INSERT INTO curated.report_definition (slug, name, output_kind, "
            "languages_supported) VALUES (?, ?, 'pdf', ?) ON CONFLICT (slug) DO UPDATE "
            "SET name = excluded.name, languages_supported = excluded.languages_supported, "
            "synced_at = now()",
            [slug, name, json.dumps(sorted(languages))],
        )

    def record_run(self, run: ReportRun) -> None:
        """Write a run, or settle one already written (same ``id``)."""
        self._con.execute(
            f"INSERT OR REPLACE INTO curated.report_run ({_COLUMNS}) "  # noqa: S608
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                run.id,
                run.report_slug,
                run.task_run_id,
                run.config_snapshot_id,
                run.language,
                json.dumps(run.parameters_json),
                json.dumps(run.sources_json),
                json.dumps(run.indicator_result_set_ids),
                run.output_asset_id,
                run.status,
                run.error,
                _naive_utc(run.started_at),
                _naive_utc(run.completed_at),
            ],
        )

    def get_run(self, run_id: str) -> ReportRun | None:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM curated.report_run WHERE id = ?",  # noqa: S608
                [run_id],
            )
        )
        return None if row is None else _run(row)

    def list_runs(self, *, status: ReportRunStatus | None = None) -> list[ReportRun]:
        """Newest first."""
        where, params = ("WHERE status = ?", [status]) if status else ("", [])
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM curated.report_run {where} "  # noqa: S608
                "ORDER BY started_at DESC, id",
                params,
            )
        )
        return [_run(row) for row in rows]


def _naive_utc(moment: datetime | None) -> datetime | None:
    """TIMESTAMP holds UTC without a zone (``aware`` re-attaches it on read)."""
    if moment is None or moment.tzinfo is None:
        return moment
    return moment.astimezone(UTC).replace(tzinfo=None)


def _run(row: dict[str, Any]) -> ReportRun:
    loaded = json_field
    return ReportRun(
        id=str(row["id"]),
        report_slug=row["report_slug"],
        task_run_id=str(row["task_run_id"]),
        config_snapshot_id=str(row["config_snapshot_id"]),
        language=row["language"],
        parameters_json=loaded(row["parameters_json"], {}),
        sources_json=loaded(row["sources_json"], {}),
        indicator_result_set_ids=[
            str(i) for i in loaded(row["indicator_result_set_ids"], [])
        ],
        output_asset_id=None
        if row["output_asset_id"] is None
        else str(row["output_asset_id"]),
        status=row["status"],
        error=row["error"],
        started_at=aware(row["started_at"]),
        completed_at=aware(row["completed_at"]),
    )


__all__ = ["DuckdbReportRunRepository", "ReportRun", "ReportRunStatus"]
