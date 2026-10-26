"""Postgres ``IngestionRunRepository``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from ghsci.storage.errors import (
    DuplicateIngestionError,
    NotFoundError,
    PreconditionFailedError,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    IngestionRunId,
    ProjectId,
    RunId,
    new_row_id,
)
from ghsci.storage.interfaces.ingestion_run import IngestionRunRow, IngestionStatus
from ghsci.storage.row_mapping import ingestion_run_row
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, source_id, orchestrator, phase_run_id, transformation_step, "
    "code_version, idempotency_key, source_content_sha256, status, started_at, "
    "completed_at, parameters_json, details_json, error, config_snapshot_id"
)


def _row(d: dict[str, Any]) -> IngestionRunRow:
    return ingestion_run_row(d, json_of=json_or)


class PostgresIngestionRunRepository:
    def __init__(self, connections: PostgresConnections, project_id: ProjectId) -> None:
        self._connections = connections
        self._project_id = project_id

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
        """The duplicate-run guard is the INDEX, not a read-modify-write.

        The baseline finds-then-inserts inside `atomic()`, and says why it has
        to: "the table has no partial unique index to fall back on — DuckDB
        v1.5". This schema has one — `ux_ingestion_run_live_idempotency`, over
        `(project_id, idempotency_key) WHERE status IN ('running','succeeded')` —
        so the insert is attempted and the database arbitrates. Two applies
        racing on one key cannot both win, which under the baseline's guard is
        true only because DuckDB admits a single writer.

        The error is raised from the SAME read the baseline uses, so a caller
        sees the identical `DuplicateIngestionError` context either way.
        """
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            try:
                cur.execute(
                    "INSERT INTO ingestion_run (id, project_id, source_id, "
                    "orchestrator, phase_run_id, transformation_step, code_version, "
                    "idempotency_key, source_content_sha256, status, started_at, "
                    "completed_at, parameters_json, details_json, error, "
                    "config_snapshot_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, "
                    "%s, 'running', %s, NULL, %s, '{}', NULL, %s) "
                    f"RETURNING {_COLUMNS}",
                    (
                        new_row_id(),
                        self._project_id,
                        source_id,
                        orchestrator,
                        phase_run_id,
                        transformation_step,
                        code_version,
                        idempotency_key,
                        source_content_sha256,
                        datetime.now(UTC),
                        Jsonb(parameters_json or {}),
                        config_snapshot_id,
                    ),
                )
                inserted = cur.fetchone()
                duplicate: UniqueViolation | None = None
            except UniqueViolation as exc:
                # The read for the error context happens OUTSIDE this block:
                # the connection's transaction is in a failed state after the
                # violation, and `find_by_idempotency_key` would otherwise
                # check out a SECOND pooled connection while this one is held
                # — a deadlock at max_size=1.
                inserted = None
                duplicate = exc
        if duplicate is not None:
            existing = self.find_by_idempotency_key(idempotency_key)
            raise DuplicateIngestionError(
                f"ingestion_run with idempotency_key {idempotency_key!r} "
                f"already in status "
                f"{existing.status if existing else 'running'!r}",
                context={
                    "idempotency_key": idempotency_key,
                    "existing_run_id": str(existing.id) if existing else "",
                    "existing_status": existing.status if existing else "",
                },
            ) from duplicate
        assert inserted is not None, "RETURNING on a successful INSERT yields a row"
        return _row(inserted)

    def complete_ingestion_run(
        self,
        run_id: IngestionRunId,
        *,
        status: Literal["succeeded", "failed", "cancelled"],
        completed_at: datetime,
        details_json: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> IngestionRunRow:
        # COALESCE instead of the baseline's two-branch statement: "leave
        # details_json alone unless the caller passed one" is the same rule
        # expressed once.
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "UPDATE ingestion_run SET status = %s, completed_at = %s, "
                "details_json = COALESCE(%s, details_json), error = %s "
                f"WHERE project_id = %s AND id = %s RETURNING {_COLUMNS}",
                (
                    status,
                    completed_at,
                    None if details_json is None else Jsonb(details_json),
                    error,
                    self._project_id,
                    run_id,
                ),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(str(run_id))
        return _row(row)

    def get(self, run_id: IngestionRunId) -> IngestionRunRow:
        row = self._one(
            f"SELECT {_COLUMNS} FROM ingestion_run WHERE project_id = %s AND id = %s",
            (self._project_id, run_id),
        )
        if row is None:
            raise NotFoundError(str(run_id))
        return row

    def find_by_idempotency_key(self, idempotency_key: str) -> IngestionRunRow | None:
        return self._one(
            f"SELECT {_COLUMNS} FROM ingestion_run "
            "WHERE project_id = %s AND idempotency_key = %s "
            "AND status IN ('running', 'succeeded') LIMIT 1",
            (self._project_id, idempotency_key),
        )

    def record_reuse(
        self, run_id: IngestionRunId, *, phase_run_id: RunId
    ) -> IngestionRunRow:
        # One guarded UPDATE where the baseline reads first: no row back means
        # the run is unknown or has not succeeded, and the read says which.
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "UPDATE ingestion_run SET phase_run_id = %s WHERE project_id = %s "
                f"AND id = %s AND status = 'succeeded' RETURNING {_COLUMNS}",
                (phase_run_id, self._project_id, run_id),
            )
            row = cur.fetchone()
        if row is None:
            existing = self.get(run_id)
            raise PreconditionFailedError(
                f"ingestion_run {run_id} is {existing.status!r}; only a "
                "succeeded run can be reused",
                context={"run_id": str(run_id), "status": existing.status},
            )
        return _row(row)

    def list_by_phase_run(self, phase_run_id: RunId) -> list[IngestionRunRow]:
        return self._all(
            f"SELECT {_COLUMNS} FROM ingestion_run "
            "WHERE project_id = %s AND phase_run_id = %s ORDER BY started_at DESC",
            (self._project_id, phase_run_id),
        )

    def list_by_source(
        self, source_id: DataSourceId, *, status: IngestionStatus | None = None
    ) -> list[IngestionRunRow]:
        clause = "AND status = %s " if status is not None else ""
        params: list[Any] = [
            self._project_id,
            source_id,
            *([status] if status is not None else []),
        ]
        return self._all(
            f"SELECT {_COLUMNS} FROM ingestion_run "
            f"WHERE project_id = %s AND source_id = %s {clause}"
            "ORDER BY started_at DESC",
            tuple(params),
        )

    def list_by_ids(self, run_ids: Sequence[IngestionRunId]) -> list[IngestionRunRow]:
        if not run_ids:
            return []
        # `= ANY(%s)` takes the list as one parameter, where the baseline builds
        # a placeholder string sized to the batch. Same safety, one bind.
        return self._all(
            f"SELECT {_COLUMNS} FROM ingestion_run "
            "WHERE project_id = %s AND id = ANY(%s) ORDER BY started_at DESC",
            (self._project_id, list(run_ids)),
        )

    def reconcile_orphaned(self) -> int:
        with self._connections.connection() as conn:
            cur = conn.execute(
                "UPDATE ingestion_run SET status = 'failed', completed_at = %s, "
                "error = 'orphaned' WHERE project_id = %s AND status = 'running'",
                (datetime.now(UTC), self._project_id),
            )
            return cur.rowcount

    # -- internals ---------------------------------------------------

    def _one(self, query: str, params: tuple[Any, ...]) -> IngestionRunRow | None:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            row = cur.fetchone()
        return None if row is None else _row(row)

    def _all(self, query: str, params: tuple[Any, ...]) -> list[IngestionRunRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            return [_row(r) for r in cur.fetchall()]


__all__ = ["PostgresIngestionRunRepository"]
