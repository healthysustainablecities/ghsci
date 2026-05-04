"""In-memory ``IngestionQuarantineRepository``.

Reads only — quarantine writes happen inside
``IngestionRunRepository.complete_ingestion_run`` per
``06_CANONICAL_DATA_MODEL.md``; M5 wires that path when loaders begin
producing quarantine records. v1 tests verify the read surface
against an empty store.
"""

from __future__ import annotations

from collections import Counter
from typing import cast

from ghsci.storage.ids import IngestionRunId
from ghsci.storage.interfaces.ingestion_quarantine import (
    QuarantineErrorCode,
    QuarantineRow,
    QuarantineSummary,
)


class InMemoryIngestionQuarantineRepository:
    def __init__(self) -> None:
        self._rows: list[QuarantineRow] = []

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
