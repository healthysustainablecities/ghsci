"""Postgres ``TaskRepository`` — global ``tasks`` table."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg.errors import ForeignKeyViolation
from psycopg.types.json import Jsonb

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.errors import NotFoundError, PreconditionFailedError
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    ReportRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.task import TaskRow, TaskStatus, TaskWrite
from ghsci.storage.row_mapping import task_row
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import dict_cursor, json_or

_COLUMNS = (
    "id, run_id, kind, node_ref, depends_on_task_ids, status, "
    "ingestion_run_id, indicator_result_set_id, report_run_id, "
    "started_at, completed_at, error, attempt, created_at"
)


def _row(d: dict[str, Any]) -> TaskRow:
    return task_row(d, json_of=json_or)


class PostgresTaskRepository:
    def __init__(self, connections: PostgresConnections) -> None:
        self._connections = connections

    def bulk_insert_tasks(self, tasks: list[TaskWrite]) -> list[TaskRow]:
        if not tasks:
            return []
        base = datetime.now(UTC)
        # Distinct created_at per row, exactly as the baseline: list_for_run
        # orders by it, and equal timestamps make a batch's order arbitrary.
        params = [
            (
                w.id,
                w.run_id,
                w.kind,
                w.node_ref,
                Jsonb([str(d) for d in w.depends_on_task_ids]),
                w.status,
                base + timedelta(microseconds=seq),
            )
            for seq, w in enumerate(tasks)
        ]
        try:
            with self._connections.connection() as conn, conn.transaction():
                # No pre-flight loop validating every run_id. The baseline needs
                # one because migration 0002 drops the FK for a DuckDB limitation;
                # here tasks.run_id is a real foreign key, so the database makes
                # the same check atomically and without the extra round trips.
                with dict_cursor(conn) as cur:
                    cur.executemany(
                        "INSERT INTO tasks (id, run_id, kind, node_ref, "
                        "depends_on_task_ids, status, attempt, created_at) "
                        f"VALUES (%s, %s, %s, %s, %s, %s, 1, %s) RETURNING {_COLUMNS}",
                        params,
                        returning=True,
                    )
                    return _drain(cur)
        except ForeignKeyViolation as exc:
            # Same error type and shape the baseline's hand-rolled check raises,
            # so a caller cannot tell which adapter refused it.
            raise NotFoundError(
                f"cannot insert tasks: run {_missing_run(tasks)} does not exist"
            ) from exc

    def list_for_run(self, run_id: RunId) -> list[TaskRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                f"SELECT {_COLUMNS} FROM tasks WHERE run_id = %s ORDER BY created_at",
                (run_id,),
            )
            return [_row(r) for r in cur.fetchall()]

    def get(self, task_id: TaskId) -> TaskRow:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(f"SELECT {_COLUMNS} FROM tasks WHERE id = %s", (task_id,))
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(f"task {task_id} not found")
        return _row(row)

    def mark_task_running(self, task_id: TaskId, *, started_at: datetime) -> TaskRow:
        # The state-machine guard is in the UPDATE's WHERE clause rather than in
        # a preceding SELECT. The baseline reads, checks, then writes, which is
        # only sound while one writer is in the database — two workers claiming
        # one task both pass the check. Here the row is claimed or it is not, and
        # zero rows updated is the answer to "somebody else got it".
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "UPDATE tasks SET status = 'running', started_at = %s "
                f"WHERE id = %s AND status IN ('pending', 'ready') RETURNING {_COLUMNS}",
                (started_at, task_id),
            )
            claimed = cur.fetchone()
            if claimed is not None:
                return _row(claimed)
            cur.execute(f"SELECT {_COLUMNS} FROM tasks WHERE id = %s", (task_id,))
            existing = cur.fetchone()
        if existing is None:
            raise NotFoundError(f"task {task_id} not found")
        raise PreconditionFailedError(
            f"task {task_id} cannot transition to running from "
            f"{existing['status']!r}; expected pending|ready"
        )

    def complete_task(
        self,
        task_id: TaskId,
        *,
        status: TaskStatus,
        completed_at: datetime,
        ingestion_run_id: IngestionRunId | None = None,
        indicator_result_set_id: IndicatorResultSetId | None = None,
        report_run_id: ReportRunId | None = None,
        error: str | None = None,
        performance_json: TaskPerformanceMetrics | None = None,
    ) -> TaskRow:
        # Legacy rows predate workflow telemetry; the control-plane adapter
        # persists this field. Same omission as the baseline, deliberately.
        del performance_json
        # COALESCE does the baseline's read-then-merge in the statement: "keep
        # what is there unless the caller passed something".
        #
        # Terminal states are terminal: the WHERE guards the transition the
        # way `mark_task_running` does, so a late worker cannot overwrite a
        # result another writer already settled (cancelled → succeeded was the
        # concrete hazard). Repeating the SAME terminal status is idempotent
        # success — a crashed completer's retry.
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(
                "UPDATE tasks SET status = %s, completed_at = %s, "
                "ingestion_run_id = COALESCE(%s, ingestion_run_id), "
                "indicator_result_set_id = COALESCE(%s, indicator_result_set_id), "
                "report_run_id = COALESCE(%s, report_run_id), "
                "error = %s WHERE id = %s "
                "AND status IN ('pending', 'ready', 'running') "
                f"RETURNING {_COLUMNS}",
                (
                    status,
                    completed_at,
                    ingestion_run_id,
                    indicator_result_set_id,
                    report_run_id,
                    error,
                    task_id,
                ),
            )
            row = cur.fetchone()
            if row is not None:
                return _row(row)
            cur.execute(f"SELECT {_COLUMNS} FROM tasks WHERE id = %s", (task_id,))
            existing = cur.fetchone()
        if existing is None:
            raise NotFoundError(f"task {task_id} not found")
        if existing["status"] == status:
            return _row(existing)
        raise PreconditionFailedError(
            f"task {task_id} is already {existing['status']!r}; "
            f"cannot complete as {status!r}"
        )

    def transition_ready(
        self, task_ids: list[TaskId], *, status: TaskStatus = "ready"
    ) -> None:
        if not task_ids:
            return
        # One statement over the whole list, where the baseline loops. `= ANY`
        # takes a list parameter directly, so the batch is not rebuilt per id.
        with self._connections.connection() as conn:
            conn.execute(
                "UPDATE tasks SET status = %s "
                "WHERE id = ANY(%s) AND status = 'pending'",
                (status, list(task_ids)),
            )

    def reconcile_orphaned(self) -> int:
        """Fail the non-terminal tasks of provably-dead launchers.

        Tasks carry no launcher key of their own — they are reached through
        their run, so the scoping lives once, in the runs table, and this
        query follows it. The predicate is the run repository's, verbatim;
        see `PostgresRunRepository.reconcile_orphaned` for why evidence
        replaces the baseline's every-row sweep.
        """
        with self._connections.connection() as conn:
            cur = conn.execute(
                "UPDATE tasks SET status = 'failed', completed_at = %s, "
                "error = 'orphaned' WHERE status IN ('pending', 'ready', 'running') "
                "AND run_id IN (SELECT id FROM runs WHERE "
                "launcher_lock_key IS NULL OR NOT EXISTS ("
                "  SELECT 1 FROM pg_locks l WHERE l.locktype = 'advisory' "
                "  AND l.granted AND l.objsubid = 1 "
                "  AND l.classid = ((launcher_lock_key >> 32) & x'FFFFFFFF'::bigint)::oid "
                "  AND l.objid = (launcher_lock_key & x'FFFFFFFF'::bigint)::oid))",
                (datetime.now(UTC),),
            )
            return cur.rowcount

    def delete_for_project(self, project_id: ProjectId) -> None:
        with self._connections.connection() as conn:
            conn.execute(
                "DELETE FROM tasks WHERE run_id IN "
                "(SELECT id FROM runs WHERE project_id = %s)",
                (project_id,),
            )


def _drain(cur: Any) -> list[TaskRow]:
    """Collect one row per statement from an executemany(returning=True)."""
    rows: list[TaskRow] = []
    while True:
        row = cur.fetchone()
        if row is not None:
            rows.append(_row(row))
        if not cur.nextset():
            break
    return rows


def _missing_run(tasks: list[TaskWrite]) -> RunId:
    """The run id to name in the error. Batches come from one run in every real
    caller, so the first is the one the user needs told about."""
    return tasks[0].run_id
