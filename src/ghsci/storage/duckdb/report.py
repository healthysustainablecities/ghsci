"""DuckDB-backed ``ReportCatalogRepository`` + ``ReportRunRepository``.

``ReportCatalogRepository.sync`` upserts each definition via
``INSERT ... ON CONFLICT (slug) DO UPDATE`` so a re-sync after any
``report_run`` rows have been written succeeds (DuckDB v1.x rejects
DELETE on parents referenced by child FKs; ON CONFLICT DO UPDATE is
exempted). Definitions whose slug is missing from the new manifest
are left in place — same rationale as ``IndicatorCatalogRepository``
(see that module's docstring).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb._shared import (
    aware as _aware,
)
from ghsci.storage.duckdb._shared import (
    coerce_json,
    fetch_all_dicts,
    fetch_one_dict,
)
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FileAssetId,
    IndicatorResultSetId,
    ReportRunId,
    TaskRunId,
)
from ghsci.storage.interfaces.report import (
    ReportDefinitionRow,
    ReportRunRow,
)

_DEF_COLUMNS = (
    "slug, name, category, output_kind, languages_supported, "
    "inputs_json, parameters_json, metadata_json, synced_at"
)
_RUN_COLUMNS = (
    "id, report_slug, task_run_id, config_snapshot_id, language, "
    "parameters_json, sources_json, indicator_result_set_ids, "
    "output_asset_id, status, error, started_at, completed_at"
)


def _def_from_dict(d: dict[str, Any]) -> ReportDefinitionRow:
    return ReportDefinitionRow(
        slug=d["slug"],
        name=d["name"],
        category=d["category"],
        output_kind=d["output_kind"],
        languages_supported=coerce_json(d["languages_supported"]) or [],
        inputs_json=coerce_json(d["inputs_json"]) or {},
        parameters_json=coerce_json(d["parameters_json"]) or {},
        metadata_json=coerce_json(d["metadata_json"]) or {},
        synced_at=_aware(d["synced_at"]),
    )


def _run_from_dict(d: dict[str, Any]) -> ReportRunRow:
    rs_ids = coerce_json(d["indicator_result_set_ids"]) or []
    return ReportRunRow(
        id=ReportRunId(d["id"]),
        report_slug=d["report_slug"],
        task_run_id=TaskRunId(d["task_run_id"]),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        language=d["language"],
        parameters_json=coerce_json(d["parameters_json"]) or {},
        sources_json=coerce_json(d["sources_json"]) or {},
        indicator_result_set_ids=[IndicatorResultSetId(i) for i in rs_ids],
        output_asset_id=(
            FileAssetId(d["output_asset_id"])
            if d["output_asset_id"] is not None
            else None
        ),
        status=d["status"],
        error=d["error"],
        started_at=_aware(d["started_at"]),
        completed_at=_aware(d["completed_at"]),
    )


class DuckdbReportCatalogRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def sync(self, definitions: list[ReportDefinitionRow]) -> None:
        now = datetime.now(UTC)
        with atomic(self._con):
            for d in definitions:
                self._con.execute(
                    f"INSERT INTO curated.report_definition ({_DEF_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (slug) DO UPDATE SET "
                    "name = excluded.name, "
                    "category = excluded.category, "
                    "output_kind = excluded.output_kind, "
                    "languages_supported = excluded.languages_supported, "
                    "inputs_json = excluded.inputs_json, "
                    "parameters_json = excluded.parameters_json, "
                    "metadata_json = excluded.metadata_json, "
                    "synced_at = excluded.synced_at",
                    [
                        d.slug,
                        d.name,
                        d.category,
                        d.output_kind,
                        json.dumps(list(d.languages_supported)),
                        json.dumps(d.inputs_json or {}),
                        json.dumps(d.parameters_json or {}),
                        json.dumps(d.metadata_json or {}),
                        now,
                    ],
                )

    def list_active(self) -> list[ReportDefinitionRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_DEF_COLUMNS} FROM curated.report_definition ORDER BY slug"
            )
        )
        return [_def_from_dict(r) for r in rows]

    def get(self, slug: str) -> ReportDefinitionRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_DEF_COLUMNS} FROM curated.report_definition WHERE slug = ?",
                [slug],
            )
        )
        if row is None:
            raise NotFoundError(slug)
        return _def_from_dict(row)


class DuckdbReportRunRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def open_report_run(
        self,
        *,
        report_slug: str,
        task_run_id: TaskRunId,
        config_snapshot_id: ConfigSnapshotId,
        language: str,
        parameters_json: dict[str, Any],
        sources_json: dict[str, Any] | None = None,
        indicator_result_set_ids: list[IndicatorResultSetId] | None = None,
    ) -> ReportRunRow:
        new_id = uuid4()
        now = datetime.now(UTC)
        self._con.execute(
            f"INSERT INTO curated.report_run ({_RUN_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, 'running', NULL, ?, NULL)",
            [
                str(new_id),
                report_slug,
                str(task_run_id),
                str(config_snapshot_id),
                language,
                json.dumps(parameters_json or {}),
                json.dumps(sources_json or {}),
                json.dumps([str(i) for i in (indicator_result_set_ids or [])]),
                now,
            ],
        )
        return self.get(ReportRunId(new_id))

    def complete_report_run(
        self,
        run_id: ReportRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        output_asset_id: FileAssetId | None = None,
        error: str | None = None,
    ) -> ReportRunRow:
        existing = self._con.execute(
            "SELECT 1 FROM curated.report_run WHERE id = ?",
            [str(run_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(run_id))
        self._con.execute(
            "UPDATE curated.report_run "
            "SET status = ?, completed_at = ?, output_asset_id = ?, error = ? "
            "WHERE id = ?",
            [
                status,
                completed_at,
                str(output_asset_id) if output_asset_id is not None else None,
                error,
                str(run_id),
            ],
        )
        return self.get(run_id)

    def get(self, run_id: ReportRunId) -> ReportRunRow:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_RUN_COLUMNS} FROM curated.report_run WHERE id = ?",
                [str(run_id)],
            )
        )
        if row is None:
            raise NotFoundError(str(run_id))
        return _run_from_dict(row)

    def list_runs(self, *, language: str | None = None) -> list[ReportRunRow]:
        if language is None:
            rows = fetch_all_dicts(
                self._con.execute(
                    f"SELECT {_RUN_COLUMNS} FROM curated.report_run "
                    "ORDER BY started_at DESC"
                )
            )
        else:
            rows = fetch_all_dicts(
                self._con.execute(
                    f"SELECT {_RUN_COLUMNS} FROM curated.report_run "
                    "WHERE language = ? ORDER BY started_at DESC",
                    [language],
                )
            )
        return [_run_from_dict(r) for r in rows]


__all__ = ["DuckdbReportCatalogRepository", "DuckdbReportRunRepository"]
