"""DuckDB ``TaskRepository`` — global ``tasks`` table."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import duckdb

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.duckdb._shared import coerce_json, fetch_all_dicts, fetch_one_dict
from ghsci.storage.duckdb.transactions import atomic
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

_COLUMNS = (
    "id, run_id, kind, node_ref, depends_on_task_ids, status, "
    "ingestion_run_id, indicator_result_set_id, report_run_id, "
    "started_at, completed_at, error, attempt, created_at"
)


def _row_from_dict(d: dict[str, Any]) -> TaskRow:
    return TaskRow(
        id=TaskId(d["id"]),
        run_id=RunId(d["run_id"]),
        kind=d["kind"],
        node_ref=d["node_ref"],
        depends_on_task_ids=[
            TaskId(dep) for dep in (coerce_json(d["depends_on_task_ids"]) or [])
        ],
        status=d["status"],
        ingestion_run_id=IngestionRunId(d["ingestion_run_id"])
        if d["ingestion_run_id"] is not None
        else None,
        indicator_result_set_id=IndicatorResultSetId(d["indicator_result_set_id"])
        if d["indicator_result_set_id"] is not None
        else None,
        report_run_id=ReportRunId(d["report_run_id"])
        if d["report_run_id"] is not None
        else None,
        started_at=d["started_at"],
        completed_at=d["completed_at"],
        error=d["error"],
        attempt=d["attempt"],
        created_at=d["created_at"],
    )


class DuckdbTaskRepository:
    def __init__(self, con: duckdb.DuckDBPyConnection) -> None:
        self._con = con

    def bulk_insert_tasks(self, tasks: list[TaskWrite]) -> list[TaskRow]:
        if not tasks:
            return []
        # App-layer FK: tasks.run_id → runs.id (FK was dropped in
        # migration 0002 because DuckDB v1.x blocks UPDATEs on
        # FK-referenced parents). Validate every distinct run_id
        # before inserting; raise NotFoundError on miss to match
        # the M4 indicator_result.feature_id pattern.
        run_ids = {w.run_id for w in tasks}
        with atomic(self._con):
            for rid in run_ids:
                row = self._con.execute(
                    "SELECT 1 FROM runs WHERE id = ?", [rid]
                ).fetchone()
                if row is None:
                    raise NotFoundError(
                        f"cannot insert tasks: run {rid} does not exist"
                    )
            base_time = datetime.now(UTC)
            for seq, w in enumerate(tasks):
                # Distinct created_at per row keeps list_for_run's
                # ORDER BY created_at deterministic within a batch.
                # 1 microsecond resolution accommodates 1M tasks/run;
                # v1's largest run is ~30 tasks.
                self._con.execute(
                    "INSERT INTO tasks "
                    "(id, run_id, kind, node_ref, depends_on_task_ids, status, "
                    " attempt, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                    [
                        w.id,
                        w.run_id,
                        w.kind,
                        w.node_ref,
                        json.dumps([str(d) for d in w.depends_on_task_ids]),
                        w.status,
                        base_time + timedelta(microseconds=seq),
                    ],
                )
        return [self.get(w.id) for w in tasks]

    def list_for_run(self, run_id: RunId) -> list[TaskRow]:
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_COLUMNS} FROM tasks WHERE run_id = ? ORDER BY created_at",
                [run_id],
            )
        )
        return [_row_from_dict(r) for r in rows]

    def get(self, task_id: TaskId) -> TaskRow:
        row = fetch_one_dict(
            self._con.execute(f"SELECT {_COLUMNS} FROM tasks WHERE id = ?", [task_id])
        )
        if row is None:
            raise NotFoundError(f"task {task_id} not found")
        return _row_from_dict(row)

    def mark_task_running(self, task_id: TaskId, *, started_at: datetime) -> TaskRow:
        # State-machine guard: only transition pending|ready → running.
        # Re-running a terminal or already-running task is a logic bug
        # the caller should see, not silently allow.
        existing = self.get(task_id)
        if existing.status not in ("pending", "ready"):
            raise PreconditionFailedError(
                f"task {task_id} cannot transition to running from "
                f"{existing.status!r}; expected pending|ready"
            )
        self._con.execute(
            "UPDATE tasks SET status = 'running', started_at = ? WHERE id = ?",
            [started_at, task_id],
        )
        return self.get(task_id)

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
        # Legacy DuckDB task rows predate workflow telemetry. The control-plane
        # adapter persists this field; retain protocol compatibility here while
        # old run endpoints coexist.
        del performance_json
        existing = self.get(task_id)
        ir_id = ingestion_run_id or existing.ingestion_run_id
        rs_id = indicator_result_set_id or existing.indicator_result_set_id
        rr_id = report_run_id or existing.report_run_id
        self._con.execute(
            "UPDATE tasks SET status = ?, completed_at = ?, "
            "ingestion_run_id = ?, indicator_result_set_id = ?, "
            "report_run_id = ?, error = ? WHERE id = ?",
            [status, completed_at, ir_id, rs_id, rr_id, error, task_id],
        )
        return self.get(task_id)

    def transition_ready(
        self, task_ids: list[TaskId], *, status: TaskStatus = "ready"
    ) -> None:
        if not task_ids:
            return
        with atomic(self._con):
            for tid in task_ids:
                self._con.execute(
                    "UPDATE tasks SET status = ? WHERE id = ? AND status = 'pending'",
                    [status, tid],
                )

    def reconcile_orphaned(self) -> int:
        cur = self._con.execute(
            "UPDATE tasks SET status = 'failed', completed_at = ?, "
            "error = 'orphaned' "
            "WHERE status IN ('pending', 'ready', 'running')",
            [datetime.now(UTC)],
        )
        affected = getattr(cur, "rowcount", 0) or 0
        return int(affected)

    def delete_for_project(self, project_id: ProjectId) -> None:
        # ``tasks.run_id`` has no SQL FK (dropped), so delete by joining to
        # ``runs`` (which must still exist — caller deletes runs after).
        self._con.execute(
            "DELETE FROM tasks WHERE run_id IN "
            "(SELECT id FROM runs WHERE project_id = ?)",
            [str(project_id)],
        )
