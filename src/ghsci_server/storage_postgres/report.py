"""Postgres ``ReportCatalogRepository`` + ``ReportRunRepository``.

``report_definition`` is deployment-global, like ``indicator_definition``:
the slug is the primary key and definitions come from the code registry, so
two projects sharing a deployment share them. ``report_run`` rows are the
per-project work records and filter on ``project_id`` everywhere.

The baseline's per-row ``ON CONFLICT`` loop in ``sync`` exists because that
is how DuckDB re-syncs past FK-referenced parents; here one ``executemany``
of the same upsert does the whole manifest. Definitions missing from a new
manifest are left in place — same rationale as the indicator catalog.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from psycopg.types.json import Jsonb

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    FileAssetId,
    IndicatorResultSetId,
    ProjectId,
    ReportRunId,
    TaskRunId,
    new_row_id,
)
from ghsci.storage.interfaces.report import (
    ReportDefinitionRow,
    ReportRunRow,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_DEF_COLUMNS = (
    "slug, name, category, output_kind, languages_supported, "
    "inputs_json, parameters_json, metadata_json, synced_at"
)
_RUN_COLUMNS = (
    "id, report_slug, task_run_id, config_snapshot_id, language, "
    "parameters_json, sources_json, indicator_result_set_ids, "
    "output_asset_id, status, error, started_at, completed_at"
)


def _def_row(d: dict[str, Any]) -> ReportDefinitionRow:
    return ReportDefinitionRow(
        slug=d["slug"],
        name=d["name"],
        category=d["category"],
        output_kind=d["output_kind"],
        languages_supported=json_or(d["languages_supported"], []),
        inputs_json=json_or(d["inputs_json"], {}),
        parameters_json=json_or(d["parameters_json"], {}),
        metadata_json=json_or(d["metadata_json"], {}),
        synced_at=d["synced_at"],
    )


def _run_row(d: dict[str, Any]) -> ReportRunRow:
    return ReportRunRow(
        id=ReportRunId(d["id"]),
        report_slug=d["report_slug"],
        task_run_id=TaskRunId(d["task_run_id"]),
        config_snapshot_id=ConfigSnapshotId(d["config_snapshot_id"]),
        language=d["language"],
        parameters_json=json_or(d["parameters_json"], {}),
        sources_json=json_or(d["sources_json"], {}),
        indicator_result_set_ids=[
            IndicatorResultSetId(i) for i in json_or(d["indicator_result_set_ids"], [])
        ],
        output_asset_id=(
            FileAssetId(d["output_asset_id"])
            if d["output_asset_id"] is not None
            else None
        ),
        status=d["status"],
        error=d["error"],
        started_at=d["started_at"],
        completed_at=d["completed_at"],
    )


class PostgresReportCatalogRepository:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

    def sync(self, definitions: list[ReportDefinitionRow]) -> None:
        if not definitions:
            return
        now = datetime.now(UTC)
        with self._connections.connection() as conn, conn.transaction():
            conn.cursor().executemany(
                f"INSERT INTO report_definition ({_DEF_COLUMNS}) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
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
                    (
                        d.slug,
                        d.name,
                        d.category,
                        d.output_kind,
                        Jsonb(list(d.languages_supported)),
                        Jsonb(d.inputs_json or {}),
                        Jsonb(d.parameters_json or {}),
                        Jsonb(d.metadata_json or {}),
                        now,
                    )
                    for d in definitions
                ],
            )

    def list_active(self) -> list[ReportDefinitionRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(f"SELECT {_DEF_COLUMNS} FROM report_definition ORDER BY slug")
            return [_def_row(d) for d in cur.fetchall()]

    def get(self, slug: str) -> ReportDefinitionRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_DEF_COLUMNS} FROM report_definition WHERE slug = %s",
                (slug,),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(slug)
        return _def_row(row)


class PostgresReportRunRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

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
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "INSERT INTO report_run (id, project_id, report_slug, task_run_id, "
                "config_snapshot_id, language, parameters_json, sources_json, "
                "indicator_result_set_ids, output_asset_id, status, error, "
                "started_at, completed_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NULL, 'running', "
                "NULL, %s, NULL) "
                f"RETURNING {_RUN_COLUMNS}",
                (
                    str(new_row_id()),
                    self._project_id,
                    report_slug,
                    str(task_run_id),
                    str(config_snapshot_id),
                    language,
                    Jsonb(parameters_json or {}),
                    Jsonb(sources_json or {}),
                    Jsonb([str(i) for i in (indicator_result_set_ids or [])]),
                    datetime.now(UTC),
                ),
            )
            inserted = cur.fetchone()
        assert inserted is not None
        return _run_row(inserted)

    def complete_report_run(
        self,
        run_id: ReportRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        output_asset_id: FileAssetId | None = None,
        error: str | None = None,
    ) -> ReportRunRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "UPDATE report_run "
                "SET status = %s::report_run_status, completed_at = %s, "
                "output_asset_id = %s, error = %s "
                "WHERE project_id = %s AND id = %s "
                f"RETURNING {_RUN_COLUMNS}",
                (
                    status,
                    completed_at,
                    str(output_asset_id) if output_asset_id is not None else None,
                    error,
                    self._project_id,
                    str(run_id),
                ),
            )
            updated = cur.fetchone()
        if updated is None:
            raise NotFoundError(str(run_id))
        return _run_row(updated)

    def get(self, run_id: ReportRunId) -> ReportRunRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_RUN_COLUMNS} FROM report_run "
                "WHERE project_id = %s AND id = %s",
                (self._project_id, str(run_id)),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(str(run_id))
        return _run_row(row)

    def list_runs(self, *, language: str | None = None) -> list[ReportRunRow]:
        clauses = ["project_id = %s"]
        params: list[Any] = [self._project_id]
        if language is not None:
            clauses.append("language = %s")
            params.append(language)
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_RUN_COLUMNS} FROM report_run "
                f"WHERE {' AND '.join(clauses)} ORDER BY started_at DESC",
                params,
            )
            return [_run_row(d) for d in cur.fetchall()]


__all__ = ["PostgresReportCatalogRepository", "PostgresReportRunRepository"]
