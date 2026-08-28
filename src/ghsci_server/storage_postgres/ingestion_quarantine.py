"""Postgres ``IngestionQuarantineRepository``.

The last ordinary repository slice. ``ingestion_run_id`` carries a real
foreign key here: quarantine rows are written by loaders DURING the run
they belong to, so every writer resolves the id — the opposite situation
from the lineage-token columns whose keys were removed.

The baseline inserts row by row; one ``unnest`` statement does the batch,
as everywhere else in this adapter.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

from psycopg.types.json import Jsonb

from ghsci.storage.ids import (
    IngestionRunId,
    ProjectId,
    QuarantineRowId,
    new_row_id,
)
from ghsci.storage.interfaces.ingestion_quarantine import (
    QuarantineErrorCode,
    QuarantineRow,
    QuarantineSummary,
    QuarantineWrite,
)
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, ingestion_run_id, record_kind, target_feature_type_slug, "
    "target_attribute_key, payload_json, error_code, error_detail, "
    "expectation_id, created_at"
)


def _row(d: dict[str, Any]) -> QuarantineRow:
    return QuarantineRow(
        id=QuarantineRowId(d["id"]),
        ingestion_run_id=IngestionRunId(d["ingestion_run_id"]),
        record_kind=d["record_kind"],
        target_feature_type_slug=d["target_feature_type_slug"],
        target_attribute_key=d["target_attribute_key"],
        payload_json=json_or(d["payload_json"], {}),
        error_code=d["error_code"],
        error_detail=d["error_detail"],
        expectation_id=d["expectation_id"],
        created_at=d["created_at"],
    )


class PostgresIngestionQuarantineRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

    def record_quarantine_rows(self, rows: list[QuarantineWrite]) -> int:
        if not rows:
            return 0
        now = datetime.now(UTC)
        with self._connections.connection() as conn:
            conn.execute(
                "INSERT INTO ingestion_quarantine "
                f"({_COLUMNS}, project_id) "
                "SELECT u.id, u.ingestion_run_id, u.record_kind, "
                "u.target_feature_type_slug, u.target_attribute_key, "
                "u.payload_json, u.error_code, u.error_detail, "
                "u.expectation_id, %s, %s "
                "FROM unnest(%s::uuid[], %s::uuid[], %s::quarantine_record_kind[], "
                "%s::text[], %s::text[], %s::jsonb[], %s::quarantine_error_code[], "
                "%s::text[], %s::text[]) "
                "AS u(id, ingestion_run_id, record_kind, target_feature_type_slug, "
                "target_attribute_key, payload_json, error_code, error_detail, "
                "expectation_id)",
                (
                    now,
                    self._project_id,
                    [str(new_row_id()) for _ in rows],
                    [str(r.ingestion_run_id) for r in rows],
                    [r.record_kind for r in rows],
                    [r.target_feature_type_slug for r in rows],
                    [r.target_attribute_key for r in rows],
                    [Jsonb(r.payload_json or {}) for r in rows],
                    [r.error_code for r in rows],
                    [r.error_detail for r in rows],
                    [r.expectation_id for r in rows],
                ),
            )
        return len(rows)

    def list_quarantine_records(
        self,
        *,
        ingestion_run_id: IngestionRunId,
        error_code: QuarantineErrorCode | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[QuarantineRow]:
        clauses = ["project_id = %s", "ingestion_run_id = %s"]
        params: list[Any] = [self._project_id, str(ingestion_run_id)]
        if error_code is not None:
            clauses.append("error_code = %s")
            params.append(error_code)
        if cursor is not None:
            # Subquery so an unknown cursor compares against NULL and yields
            # no rows, matching the baseline.
            clauses.append(
                "(created_at, id) > (SELECT created_at, id "
                "FROM ingestion_quarantine WHERE project_id = %s AND id = %s)"
            )
            params.extend([self._project_id, cursor])
        sql = (
            f"SELECT {_COLUMNS} FROM ingestion_quarantine "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id"
        )
        if limit is not None:
            sql += " LIMIT %s"
            params.append(int(limit))
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(sql, params)
            return [_row(d) for d in cur.fetchall()]

    def summary_for_run(self, ingestion_run_id: IngestionRunId) -> QuarantineSummary:
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT error_code, COUNT(*) FROM ingestion_quarantine "
                "WHERE project_id = %s AND ingestion_run_id = %s "
                "GROUP BY error_code",
                (self._project_id, str(ingestion_run_id)),
            ).fetchall()
        by_code = cast(
            "dict[QuarantineErrorCode, int]",
            {code: int(n) for code, n in rows},
        )
        return QuarantineSummary(
            ingestion_run_id=ingestion_run_id,
            total_records=sum(by_code.values()),
            by_error_code=by_code,
        )


__all__ = ["PostgresIngestionQuarantineRepository"]
