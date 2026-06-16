"""DuckDB-backed ``IngestionRunRepository``.

Idempotency-key uniqueness for ``running``/``succeeded`` rows is
enforced via repository-level read-modify-write inside the per-project
single-writer transaction (DuckDB v1.5 has no partial unique indexes;
see ``02_DATABASE_ARCHITECTURE.md``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import uuid4

import duckdb

from ghsci.storage.duckdb.transactions import atomic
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

_COLUMNS = (
    "id, source_id, orchestrator, orchestrator_run_id, "
    "transformation_step, code_version, idempotency_key, "
    "source_content_sha256, status, started_at, completed_at, "
    "parameters_json, details_json, error, config_snapshot_id"
)


def _row_from_tuple(row: tuple[Any, ...]) -> IngestionRunRow:
    return IngestionRunRow(
        id=IngestionRunId(row[0]),
        source_id=DataSourceId(row[1]),
        orchestrator=row[2],
        orchestrator_run_id=RunId(row[3]),
        transformation_step=row[4],
        code_version=row[5],
        idempotency_key=row[6],
        source_content_sha256=row[7],
        status=row[8],
        started_at=row[9],
        completed_at=row[10],
        parameters_json=json.loads(row[11]) if isinstance(row[11], str) else row[11],
        details_json=json.loads(row[12]) if isinstance(row[12], str) else row[12],
        error=row[13],
        config_snapshot_id=ConfigSnapshotId(row[14]),
    )


class DuckdbIngestionRunRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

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
        # Read-modify-write under the per-project single-writer transaction:
        # the ``atomic()`` block holds the process-wide serialization lock
        # across the find→insert gap, so two concurrent applies with the same
        # idempotency_key can't both pass the find-check and double-insert
        # (the table has no partial unique index to fall back on — DuckDB v1.5).
        with atomic(self._con):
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

            new_id = uuid4()
            now = datetime.now(UTC)
            self._con.execute(
                f"INSERT INTO catalog.ingestion_run ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, NULL, ?, '{}', NULL, ?)",
                [
                    str(new_id),
                    str(source_id),
                    orchestrator,
                    str(orchestrator_run_id),
                    transformation_step,
                    code_version,
                    idempotency_key,
                    source_content_sha256,
                    now,
                    json.dumps(parameters_json or {}),
                    str(config_snapshot_id),
                ],
            )
            row = self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.ingestion_run WHERE id = ?",
                [str(new_id)],
            ).fetchone()
        assert row is not None
        return _row_from_tuple(row)

    def complete_ingestion_run(
        self,
        run_id: IngestionRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        details_json: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> IngestionRunRow:
        existing = self._con.execute(
            "SELECT 1 FROM catalog.ingestion_run WHERE id = ?",
            [str(run_id)],
        ).fetchone()
        if existing is None:
            raise NotFoundError(str(run_id))

        if details_json is None:
            self._con.execute(
                "UPDATE catalog.ingestion_run "
                "SET status = ?, completed_at = ?, error = ? WHERE id = ?",
                [status, completed_at, error, str(run_id)],
            )
        else:
            self._con.execute(
                "UPDATE catalog.ingestion_run "
                "SET status = ?, completed_at = ?, "
                "details_json = ?, error = ? WHERE id = ?",
                [status, completed_at, json.dumps(details_json), error, str(run_id)],
            )
        return self.get(run_id)

    def get(self, run_id: IngestionRunId) -> IngestionRunRow:
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.ingestion_run WHERE id = ?",
            [str(run_id)],
        ).fetchone()
        if row is None:
            raise NotFoundError(str(run_id))
        return _row_from_tuple(row)

    def find_by_idempotency_key(self, idempotency_key: str) -> IngestionRunRow | None:
        row = self._con.execute(
            f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
            "WHERE idempotency_key = ? AND status IN ('running', 'succeeded') "
            "LIMIT 1",
            [idempotency_key],
        ).fetchone()
        return _row_from_tuple(row) if row is not None else None

    def list_by_source(
        self,
        source_id: DataSourceId,
        *,
        status: IngestionStatus | None = None,
    ) -> list[IngestionRunRow]:
        if status is None:
            rows = self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
                "WHERE source_id = ? ORDER BY started_at DESC",
                [str(source_id)],
            ).fetchall()
        else:
            rows = self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
                "WHERE source_id = ? AND status = ? ORDER BY started_at DESC",
                [str(source_id), status],
            ).fetchall()
        return [_row_from_tuple(r) for r in rows]

    def reconcile_orphaned(self) -> int:
        cur = self._con.execute(
            "UPDATE catalog.ingestion_run SET status = 'failed', "
            "completed_at = ?, error = 'orphaned' WHERE status = 'running'",
            [datetime.now(UTC)],
        )
        affected = getattr(cur, "rowcount", 0) or 0
        return int(affected)


__all__ = ["DuckdbIngestionRunRepository"]
