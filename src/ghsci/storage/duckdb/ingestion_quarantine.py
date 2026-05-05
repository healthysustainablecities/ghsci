"""DuckDB-backed ``IngestionQuarantineRepository`` (read-only)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, cast

import duckdb

from ghsci.storage.ids import IngestionRunId, QuarantineRowId
from ghsci.storage.interfaces.ingestion_quarantine import (
    QuarantineErrorCode,
    QuarantineRow,
    QuarantineSummary,
    QuarantineWrite,
)

_COLUMNS = (
    "id, ingestion_run_id, record_kind, target_feature_type_slug, "
    "target_attribute_key, payload_json, error_code, error_detail, "
    "expectation_id, created_at"
)


def _row_from_tuple(row: tuple[Any, ...]) -> QuarantineRow:
    return QuarantineRow(
        id=QuarantineRowId(row[0]),
        ingestion_run_id=IngestionRunId(row[1]),
        record_kind=row[2],
        target_feature_type_slug=row[3],
        target_attribute_key=row[4],
        payload_json=json.loads(row[5]) if isinstance(row[5], str) else row[5],
        error_code=row[6],
        error_detail=row[7],
        expectation_id=row[8],
        created_at=row[9],
    )


class DuckdbIngestionQuarantineRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

    def record_quarantine_rows(self, rows: list[QuarantineWrite]) -> int:
        if not rows:
            return 0
        from datetime import UTC, datetime
        from uuid import uuid4

        now = datetime.now(UTC)
        for row in rows:
            self._con.execute(
                f"INSERT INTO catalog.ingestion_quarantine ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    str(uuid4()),
                    str(row.ingestion_run_id),
                    row.record_kind,
                    row.target_feature_type_slug,
                    row.target_attribute_key,
                    json.dumps(row.payload_json or {}),
                    row.error_code,
                    row.error_detail,
                    row.expectation_id,
                    now,
                ],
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
        clauses = ["ingestion_run_id = ?"]
        params: list[Any] = [str(ingestion_run_id)]
        if error_code is not None:
            clauses.append("error_code = ?")
            params.append(error_code)
        if cursor is not None:
            clauses.append(
                "(created_at, id) > "
                "(SELECT created_at, id FROM catalog.ingestion_quarantine WHERE id = ?)"
            )
            params.append(cursor)

        sql = (
            f"SELECT {_COLUMNS} FROM catalog.ingestion_quarantine "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id"
        )
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        rows: Sequence[tuple[Any, ...]] = self._con.execute(sql, params).fetchall()
        return [_row_from_tuple(r) for r in rows]

    def summary_for_run(self, ingestion_run_id: IngestionRunId) -> QuarantineSummary:
        rows = self._con.execute(
            "SELECT error_code, COUNT(*) FROM catalog.ingestion_quarantine "
            "WHERE ingestion_run_id = ? GROUP BY error_code",
            [str(ingestion_run_id)],
        ).fetchall()
        by_code = cast(
            "dict[QuarantineErrorCode, int]",
            {code: int(n) for code, n in rows},
        )
        total = sum(by_code.values())
        return QuarantineSummary(
            ingestion_run_id=ingestion_run_id,
            total_records=total,
            by_error_code=by_code,
        )


__all__ = ["DuckdbIngestionQuarantineRepository"]
