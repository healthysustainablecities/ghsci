"""DuckDB-backed ``IngestionRunRepository``.

Idempotency-key uniqueness for ``running``/``succeeded`` rows is
enforced via repository-level read-modify-write inside the per-project
single-writer transaction (DuckDB v1.5 has no partial unique indexes;
see ``02_DATABASE_ARCHITECTURE.md``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

import duckdb

from ghsci.storage.duckdb._shared import (
    fetch_all_dicts,
    fetch_one_dict,
    json_field,
)
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import (
    DuplicateIngestionError,
    NotFoundError,
    PreconditionFailedError,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    RunId,
    new_row_id,
)
from ghsci.storage.interfaces.ingestion_run import (
    IngestionRunRow,
    IngestionStatus,
)
from ghsci.storage.row_mapping import ingestion_run_row

_COLUMNS = (
    "id, source_id, orchestrator, phase_run_id, "
    "transformation_step, code_version, idempotency_key, "
    "source_content_sha256, status, started_at, completed_at, "
    "parameters_json, details_json, error, config_snapshot_id"
)


def _row_from_dict(d: dict[str, Any]) -> IngestionRunRow:
    return ingestion_run_row(d, json_of=json_field)


class DuckdbIngestionRunRepository:
    def __init__(self, connection: duckdb.DuckDBPyConnection) -> None:
        self._con = connection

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

            new_id = new_row_id()
            now = datetime.now(UTC)
            self._con.execute(
                f"INSERT INTO catalog.ingestion_run ({_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, NULL, ?, '{}', NULL, ?)",
                [
                    str(new_id),
                    str(source_id),
                    orchestrator,
                    str(phase_run_id),
                    transformation_step,
                    code_version,
                    idempotency_key,
                    source_content_sha256,
                    now,
                    json.dumps(parameters_json or {}),
                    str(config_snapshot_id),
                ],
            )
            row = fetch_one_dict(
                self._con.execute(
                    f"SELECT {_COLUMNS} FROM catalog.ingestion_run WHERE id = ?",
                    [str(new_id)],
                )
            )
        assert row is not None
        return _row_from_dict(row)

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
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.ingestion_run WHERE id = ?",
                [str(run_id)],
            )
        )
        if row is None:
            raise NotFoundError(str(run_id))
        return _row_from_dict(row)

    def find_by_idempotency_key(self, idempotency_key: str) -> IngestionRunRow | None:
        row = fetch_one_dict(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
                "WHERE idempotency_key = ? AND status IN ('running', 'succeeded') "
                "LIMIT 1",
                [idempotency_key],
            )
        )
        return _row_from_dict(row) if row is not None else None

    def record_reuse(
        self, run_id: IngestionRunId, *, phase_run_id: RunId
    ) -> IngestionRunRow:
        existing = self.get(run_id)
        if existing.status != "succeeded":
            raise PreconditionFailedError(
                f"ingestion_run {run_id} is {existing.status!r}; only a "
                "succeeded run can be reused",
                context={"run_id": str(run_id), "status": existing.status},
            )
        self._con.execute(
            "UPDATE catalog.ingestion_run SET phase_run_id = ? WHERE id = ?",
            [str(phase_run_id), str(run_id)],
        )
        return self.get(run_id)

    def list_by_phase_run(self, phase_run_id: RunId) -> list[IngestionRunRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
                "WHERE phase_run_id = ? ORDER BY started_at DESC",
                [str(phase_run_id)],
            )
        )
        return [_row_from_dict(r) for r in rows]

    def list_by_source(
        self,
        source_id: DataSourceId,
        *,
        status: IngestionStatus | None = None,
    ) -> list[IngestionRunRow]:
        if status is None:
            rows = fetch_all_dicts(
                self._con.execute(
                    f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
                    "WHERE source_id = ? ORDER BY started_at DESC",
                    [str(source_id)],
                )
            )
        else:
            rows = fetch_all_dicts(
                self._con.execute(
                    f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
                    "WHERE source_id = ? AND status = ? ORDER BY started_at DESC",
                    [str(source_id), status],
                )
            )
        return [_row_from_dict(r) for r in rows]

    def list_by_ids(self, run_ids: Sequence[IngestionRunId]) -> list[IngestionRunRow]:
        ids = [str(r) for r in run_ids]
        if not ids:
            return []
        # Placeholder count derives from len(ids) only — no caller data is
        # interpolated into the SQL text.
        placeholders = ", ".join("?" * len(ids))
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM catalog.ingestion_run "
                f"WHERE id IN ({placeholders}) ORDER BY started_at DESC",
                ids,
            )
        )
        return [_row_from_dict(r) for r in rows]

    def reconcile_orphaned(self) -> int:
        cur = self._con.execute(
            "UPDATE catalog.ingestion_run SET status = 'failed', "
            "completed_at = ?, error = 'orphaned' WHERE status = 'running'",
            [datetime.now(UTC)],
        )
        affected = getattr(cur, "rowcount", 0) or 0
        return int(affected)


__all__ = ["DuckdbIngestionRunRepository"]
