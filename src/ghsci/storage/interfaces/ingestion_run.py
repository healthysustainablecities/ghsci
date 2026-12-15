"""``IngestionRunRepository`` — ``catalog.ingestion_run`` lifecycle.

Owns one row per loader-step attempt with idempotency-key uniqueness
guard per ``06_CANONICAL_DATA_MODEL.md`` "Ingestion idempotency".
Backend handle is project-scoped; ``project_id`` is not a method
parameter here.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci._time import as_utc
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    RunId,
)

IngestionStatus = Literal["running", "succeeded", "failed", "cancelled"]


class IngestionRunRow(BaseModel):
    """One row from ``catalog.ingestion_run``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: IngestionRunId
    source_id: DataSourceId
    orchestrator: str
    phase_run_id: RunId
    transformation_step: str
    code_version: str
    idempotency_key: str
    source_content_sha256: str | None = None
    status: IngestionStatus
    started_at: datetime
    completed_at: datetime | None = None
    parameters_json: dict[str, Any] = {}
    details_json: dict[str, Any] = {}
    error: str | None = None
    config_snapshot_id: ConfigSnapshotId


def settled_at(run: IngestionRunRow) -> datetime:
    """When ``run`` last settled (its start while it runs), always aware: the order
    that picks a source's current run."""
    return as_utc(run.completed_at or run.started_at)


class IngestionRunRepository(Protocol):
    """Lifecycle for ``catalog.ingestion_run``."""

    def start_ingestion_run(
        self,
        *,
        source_id: DataSourceId,
        orchestrator: str,
        phase_run_id: RunId,
        transformation_step: str,
        code_version: str,
        idempotency_key: str,
        source_content_sha256: str | None,
        parameters_json: dict[str, Any],
        config_snapshot_id: ConfigSnapshotId,
    ) -> IngestionRunRow:
        """Reserve a ``running`` row.

        Raises ``DuplicateIngestionError`` if a ``running`` or
        ``succeeded`` row already exists for ``idempotency_key``. The
        pipeline translates that into a "reuse" decision (return the
        existing row, or wait for the running one).
        """

    def complete_ingestion_run(
        self,
        run_id: IngestionRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        details_json: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> IngestionRunRow:
        """Atomically transition the row out of ``running``."""

    def get(self, run_id: IngestionRunId) -> IngestionRunRow:
        """Single-row fetch. Raises ``NotFoundError``."""

    def find_by_idempotency_key(self, idempotency_key: str) -> IngestionRunRow | None:
        """Returns the active ``running``/``succeeded`` row, if any."""

    def record_reuse(
        self, run_id: IngestionRunId, *, phase_run_id: RunId
    ) -> IngestionRunRow:
        """Point a ``succeeded`` run at ``phase_run_id``, a later phase that reused it.

        A run is the latest state of one logical input, so it belongs to the phase
        that last produced or reused it; the phase that first made it is the
        earliest task naming it (``tasks.ingestion_run_id``), and its
        ``started_at`` is still that phase's. Nothing else on the row changes.
        Raises ``NotFoundError`` for an unknown run and ``PreconditionFailedError``
        for one that has not succeeded: only a settled input is reused."""

    def list_by_phase_run(self, phase_run_id: RunId) -> list[IngestionRunRow]:
        """The runs ``phase_run_id`` produced or reused (:meth:`record_reuse`),
        newest-first."""

    def reconcile_orphaned(self) -> int:
        """Flip every ``running`` ingestion_run to ``failed`` with
        ``error='orphaned'``. Called when a project backend is
        opened (per ``02_DATABASE_ARCHITECTURE.md`` "Cross-DB
        references and transaction policy" → reconciliation pass).
        Idempotent."""
        ...

    def list_by_source(
        self,
        source_id: DataSourceId,
        *,
        status: IngestionStatus | None = None,
    ) -> list[IngestionRunRow]:
        """History for a single source, newest-first."""

    def list_by_ids(self, run_ids: Sequence[IngestionRunId]) -> list[IngestionRunRow]:
        """Batch fetch by id, so callers holding a set of run ids issue one
        query instead of one ``get`` per id.

        Unknown ids are omitted rather than raising (the caller already
        tolerates dangling references); an empty input returns ``[]``. Bounded
        by the caller's id set, unlike a list-all over run history.
        """


__all__ = [
    "IngestionRunRepository",
    "IngestionRunRow",
    "IngestionStatus",
    "settled_at",
]
