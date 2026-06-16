"""In-memory ``IngestionQuarantineRepository``.

Reads + writes; M5 slice 7 added the write surface
(``record_quarantine_rows``) so the loader-runner's validation gate
can route per-record failures here. The architecture's
"shared-transaction with complete_ingestion_run" preference is an
M6 follow-up.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from ghsci.storage.ids import IngestionRunId, QuarantineRowId
from ghsci.storage.interfaces.ingestion_quarantine import (
    QuarantineErrorCode,
    QuarantineRow,
    QuarantineSummary,
    QuarantineWrite,
)


class InMemoryIngestionQuarantineRepository:
    def __init__(self) -> None:
        self._rows: list[QuarantineRow] = []

    def record_quarantine_rows(self, rows: list[QuarantineWrite]) -> int:
        if not rows:
            return 0
        now = datetime.now(UTC)
        for write in rows:
            self._rows.append(
                QuarantineRow(
                    id=QuarantineRowId(uuid4()),
                    ingestion_run_id=write.ingestion_run_id,
                    record_kind=write.record_kind,
                    target_feature_type_slug=write.target_feature_type_slug,
                    target_attribute_key=write.target_attribute_key,
                    payload_json=dict(write.payload_json or {}),
                    error_code=write.error_code,
                    error_detail=write.error_detail,
                    expectation_id=write.expectation_id,
                    created_at=now,
                )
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
        rows = [r for r in self._rows if r.ingestion_run_id == ingestion_run_id]
        if error_code is not None:
            rows = [r for r in rows if r.error_code == error_code]
        rows.sort(key=lambda r: r.created_at)

        # ``cursor`` is the row id of the last row from the previous
        # page; M5+ may swap to an opaque page-token, but the v1
        # surface is simple: skip until we pass the cursor.
        if cursor is not None:
            for index, row in enumerate(rows):
                if str(row.id) == cursor:
                    rows = rows[index + 1 :]
                    break
            else:
                return []

        if limit is not None:
            rows = rows[:limit]
        return rows

    def summary_for_run(self, ingestion_run_id: IngestionRunId) -> QuarantineSummary:
        rows = [r for r in self._rows if r.ingestion_run_id == ingestion_run_id]
        counts = Counter(r.error_code for r in rows)
        return QuarantineSummary(
            ingestion_run_id=ingestion_run_id,
            total_records=len(rows),
            by_error_code=cast("dict[QuarantineErrorCode, int]", dict(counts)),
        )


__all__ = ["InMemoryIngestionQuarantineRepository"]
