"""The reports a project has rendered — the Postgres half.

Same contract as the DuckDB adapter it mirrors (and the same model).

[D1] differences from the mirror: every run carries ``project_id`` (stamped
here, filtered here); ``output_asset_id`` is a real foreign key to
``file_asset``, so a run can only name a file the project registered; and
``report_definition`` is shared by every project (a kind of report, not a
project's data).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.report_run import ReportRun, ReportRunStatus
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor

_COLUMNS = (
    "id, report_slug, task_run_id, config_snapshot_id, language, parameters_json, "
    "sources_json, indicator_result_set_ids, output_asset_id, status, error, "
    "started_at, completed_at"
)


class PostgresReportRunRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def ensure_definition(self, slug: str, name: str, languages: list[str]) -> None:
        with self._connections.connection() as conn:
            conn.execute(
                "INSERT INTO report_definition (slug, name, output_kind, languages_supported) "
                "VALUES (%s, %s, 'pdf', %s) ON CONFLICT (slug) DO UPDATE SET "
                "name = EXCLUDED.name, languages_supported = EXCLUDED.languages_supported, "
                "synced_at = CURRENT_TIMESTAMP",
                (slug, name, Jsonb(sorted(languages))),
            )

    def record_run(self, run: ReportRun) -> None:
        with self._connections.connection() as conn:
            conn.execute(
                f"INSERT INTO report_run (project_id, {_COLUMNS}) "  # noqa: S608
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET "
                "parameters_json = EXCLUDED.parameters_json, "
                "sources_json = EXCLUDED.sources_json, "
                "indicator_result_set_ids = EXCLUDED.indicator_result_set_ids, "
                "output_asset_id = EXCLUDED.output_asset_id, status = EXCLUDED.status, "
                "error = EXCLUDED.error, completed_at = EXCLUDED.completed_at "
                "WHERE report_run.project_id = EXCLUDED.project_id",
                (
                    self._project_id,
                    UUID(run.id),
                    run.report_slug,
                    UUID(run.task_run_id),
                    UUID(run.config_snapshot_id),
                    run.language,
                    Jsonb(run.parameters_json),
                    Jsonb(run.sources_json),
                    Jsonb(run.indicator_result_set_ids),
                    None if run.output_asset_id is None else UUID(run.output_asset_id),
                    run.status,
                    run.error,
                    run.started_at,
                    run.completed_at,
                ),
            )

    def get_run(self, run_id: str) -> ReportRun | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM report_run WHERE project_id = %s AND id = %s",  # noqa: S608
                (self._project_id, UUID(run_id)),
            )
            row = cur.fetchone()
        return None if row is None else _run(row)

    def list_runs(self, *, status: ReportRunStatus | None = None) -> list[ReportRun]:
        """Newest first."""
        query = f"SELECT {_COLUMNS} FROM report_run WHERE project_id = %s"  # noqa: S608
        params: list[Any] = [self._project_id]
        if status is not None:
            query += " AND status = %s"
            params.append(status)
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query + " ORDER BY started_at DESC, id", params)
            rows = cur.fetchall()
        return [_run(row) for row in rows]


def _run(row: dict[str, Any]) -> ReportRun:
    # JSONB arrives parsed and UUIDs as UUID objects; the model takes strings
    return ReportRun(
        id=str(row["id"]),
        report_slug=row["report_slug"],
        task_run_id=str(row["task_run_id"]),
        config_snapshot_id=str(row["config_snapshot_id"]),
        language=row["language"],
        parameters_json=row["parameters_json"],
        sources_json=row["sources_json"],
        indicator_result_set_ids=[str(i) for i in row["indicator_result_set_ids"]],
        output_asset_id=None
        if row["output_asset_id"] is None
        else str(row["output_asset_id"]),
        status=row["status"],
        error=row["error"],
        started_at=row["started_at"],
        completed_at=row["completed_at"],
    )


__all__ = ["PostgresReportRunRepository"]
