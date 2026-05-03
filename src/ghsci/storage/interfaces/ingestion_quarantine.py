"""``IngestionQuarantineRepository`` — reads over ``catalog.ingestion_quarantine``.

Writes happen inside ``IngestionRunRepository.complete_ingestion_run`` so they
share a transaction with the run-state update (per
``06_CANONICAL_DATA_MODEL.md``); this port surfaces only reads, used
by the API's ``/runs/{run_id}/quarantine`` endpoint.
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


class IngestionQuarantineRepository(Protocol):
    """Read-only access to quarantine rows."""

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
]
