"""In-memory ``IngestionRunRepository`` with idempotency-key guard.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md`` "Ingestion
idempotency": at most one ``ingestion_run`` row exists with a given
``idempotency_key`` in ``status IN ('running', 'succeeded')``. The
guard is enforced at the repository layer — read existing rows by
key, raise ``DuplicateIngestionError`` if any non-terminal row hits.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

from ghsci.storage.errors import DuplicateIngestionError, NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    RunId,
)
from ghsci.storage.interfaces.ingestion_run import (
    IngestionRunRow,
    IngestionStatus,
)


class InMemoryIngestionRunRepository:
    def __init__(self) -> None:
        self._rows: dict[IngestionRunId, IngestionRunRow] = {}

    def start_ingestion_run(
        self,
        *,
        source_id: DataSourceId,
        orchestrator: str,
        orchestrator_run_id: RunId,
        transformation_step: str,
        code_version: str,
        idempotency_key: str,
        source_content_sha256: str | None,
        parameters_json: dict[str, Any],
        config_snapshot_id: ConfigSnapshotId,
    ) -> IngestionRunRow:
        # Repository-level idempotency-key uniqueness guard. Per the
        # architecture: ``running`` and ``succeeded`` are blocking;
        # ``failed`` and ``cancelled`` allow retries.
        existing = self.find_by_idempotency_key(idempotency_key)
        if existing is not None:
            raise DuplicateIngestionError(
                f"ingestion_run with idempotency_key {idempotency_key!r} "
                f"already in status {existing.status!r}",
                context={
                    "idempotency_key": idempotency_key,
                    "existing_run_id": str(existing.id),
                    "existing_status": existing.status,
                },
            )

        row = IngestionRunRow(
            id=IngestionRunId(uuid4()),
            source_id=source_id,
            orchestrator=orchestrator,
            orchestrator_run_id=orchestrator_run_id,
            transformation_step=transformation_step,
            code_version=code_version,
            idempotency_key=idempotency_key,
            source_content_sha256=source_content_sha256,
            status="running",
            started_at=datetime.now(UTC),
            parameters_json=dict(parameters_json or {}),
            config_snapshot_id=config_snapshot_id,
        )
        self._rows[row.id] = row
        return row

    def complete_ingestion_run(
        self,
        run_id: IngestionRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        details_json: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> IngestionRunRow:
        if run_id not in self._rows:
            raise NotFoundError(str(run_id))
        existing = self._rows[run_id]
        updated = existing.model_copy(
            update={
                "status": status,
                "completed_at": completed_at,
                "details_json": dict(details_json or existing.details_json),
                "error": error,
            }
        )
        self._rows[run_id] = updated
        return updated

    def get(self, run_id: IngestionRunId) -> IngestionRunRow:
        try:
            return self._rows[run_id]
        except KeyError as exc:
            raise NotFoundError(str(run_id)) from exc

    def find_by_idempotency_key(self, idempotency_key: str) -> IngestionRunRow | None:
        for row in self._rows.values():
            if row.idempotency_key == idempotency_key and row.status in (
                "running",
                "succeeded",
            ):
                return row
        return None

    def list_by_source(
        self,
        source_id: DataSourceId,
        *,
        status: IngestionStatus | None = None,
    ) -> list[IngestionRunRow]:
        rows = [r for r in self._rows.values() if r.source_id == source_id]
        if status is not None:
            rows = [r for r in rows if r.status == status]
        return sorted(rows, key=lambda r: r.started_at, reverse=True)

    def reconcile_orphaned(self) -> int:
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        count = 0
        for run_id, row in list(self._rows.items()):
            if row.status == "running":
                self._rows[run_id] = row.model_copy(
                    update={
                        "status": "failed",
                        "completed_at": now,
                        "error": "orphaned",
                    }
                )
                count += 1
        return count


__all__ = ["InMemoryIngestionRunRepository"]
