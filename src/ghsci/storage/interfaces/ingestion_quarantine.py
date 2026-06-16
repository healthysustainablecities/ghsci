"""``IngestionQuarantineRepository`` — ``catalog.ingestion_quarantine``.

The architecture (``06_CANONICAL_DATA_MODEL.md``) envisions
quarantine writes bundled with ``IngestionRunRepository.complete_-
ingestion_run`` so the run-state update and the failed-record
inserts share a transaction. M5 ships a simpler v1: an explicit
``record_quarantine_rows`` write method that callers (the loader
runner's validation-gate evaluator) invoke inside the same atomic
block as the loader's curated-write batch. The M6 orchestration
cutover will fold these into ``complete_ingestion_run`` once the
orchestrator owns the transaction shape.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import IngestionRunId, QuarantineRowId

# Canonical v1 vocabulary (per 05_DATA_PIPELINE.md "Validation gate"
# and the 17_API_DESIGN.md "ingestion_quarantine `error_code`
# vocabulary" table).
QuarantineErrorCode = Literal[
    "geometry_invalid",
    "geometry_empty",
    "geometry_off_region",
    "crs_mismatch",
    "null_required_field",
    "value_out_of_range",
    "unique_violation",
    "referential_integrity_violation",
    "schema_mismatch",
    "parse_error",
    "loader_specific",
]

QuarantineRecordKind = Literal["feature", "observation", "asset", "tabular_row"]


class QuarantineRow(BaseModel):
    """One row from ``catalog.ingestion_quarantine``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: QuarantineRowId
    ingestion_run_id: IngestionRunId
    record_kind: QuarantineRecordKind
    target_feature_type_slug: str | None = None
    target_attribute_key: str | None = None
    payload_json: dict[str, Any] = {}
    error_code: QuarantineErrorCode
    error_detail: str | None = None
    expectation_id: str | None = None
    created_at: datetime


class QuarantineSummary(BaseModel):
    """Per-run aggregate surfaced on run-detail responses."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ingestion_run_id: IngestionRunId
    total_records: int
    by_error_code: dict[QuarantineErrorCode, int] = {}


class QuarantineWrite(BaseModel):
    """Input shape for ``record_quarantine_rows``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ingestion_run_id: IngestionRunId
    record_kind: QuarantineRecordKind
    target_feature_type_slug: str | None = None
    target_attribute_key: str | None = None
    payload_json: dict[str, Any] = {}
    error_code: QuarantineErrorCode
    error_detail: str | None = None
    expectation_id: str | None = None


class IngestionQuarantineRepository(Protocol):
    """Reads + writes over ``catalog.ingestion_quarantine``."""

    def record_quarantine_rows(self, rows: list[QuarantineWrite]) -> int:
        """Bulk-insert ``catalog.ingestion_quarantine`` rows for
        records that failed the validation gate per
        ``05_DATA_PIPELINE.md`` "error_code vocabulary on
        ingestion_quarantine". Returns the number of rows inserted.
        v1 callers (the loader-runner's validation-gate evaluator)
        invoke this inside the loader's atomic block. M6 may fold
        this into ``IngestionRunRepository.complete_ingestion_run``;
        the read API is stable across that change."""

    def list_quarantine_records(
        self,
        *,
        ingestion_run_id: IngestionRunId,
        error_code: QuarantineErrorCode | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> list[QuarantineRow]:
        """Paginated reads keyed by ``(ingestion_run_id, error_code)``."""

    def summary_for_run(self, ingestion_run_id: IngestionRunId) -> QuarantineSummary:
        """Aggregate counts (for the run-detail surface)."""


__all__ = [
    "IngestionQuarantineRepository",
    "QuarantineErrorCode",
    "QuarantineRecordKind",
    "QuarantineRow",
    "QuarantineSummary",
    "QuarantineWrite",
]
