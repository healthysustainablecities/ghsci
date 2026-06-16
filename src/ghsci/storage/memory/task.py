"""In-memory ``TaskRepository``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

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


class InMemoryTaskRepository:
    def __init__(self) -> None:
        self._rows: dict[TaskId, TaskRow] = {}
        self._runs: Any = None  # bound by MemoryBackend wiring

    def _bind_runs(self, runs: Any) -> None:
        """Wired by ``MemoryBackend`` so ``bulk_insert_tasks`` can
        validate ``run_id`` exists (app-layer FK; the SQL FK was
        dropped in migration 0002 because DuckDB v1.x blocks UPDATE
        on FK-referenced parents)."""
        self._runs = runs

    def bulk_insert_tasks(self, tasks: list[TaskWrite]) -> list[TaskRow]:
        if not tasks:
            return []
        if self._runs is not None:
            for rid in {w.run_id for w in tasks}:
                self._runs.get(rid)  # raises NotFoundError on miss
        out: list[TaskRow] = []
        base_time = datetime.now(UTC)
        for seq, write in enumerate(tasks):
            row = TaskRow(
                id=write.id,
                run_id=write.run_id,
                kind=write.kind,
                node_ref=write.node_ref,
                depends_on_task_ids=list(write.depends_on_task_ids),
                status=write.status,
                created_at=base_time + timedelta(microseconds=seq),
            )
            self._rows[write.id] = row
            out.append(row)
        return out

    def list_for_run(self, run_id: RunId) -> list[TaskRow]:
        rows = [r for r in self._rows.values() if r.run_id == run_id]
        rows.sort(key=lambda r: r.created_at)
        return rows

    def get(self, task_id: TaskId) -> TaskRow:
        try:
            return self._rows[task_id]
        except KeyError:
            raise NotFoundError(f"task {task_id} not found") from None

    def mark_task_running(self, task_id: TaskId, *, started_at: datetime) -> TaskRow:
        row = self.get(task_id)
        if row.status not in ("pending", "ready"):
            raise PreconditionFailedError(
                f"task {task_id} cannot transition to running from "
                f"{row.status!r}; expected pending|ready"
            )
        new = row.model_copy(update={"status": "running", "started_at": started_at})
        self._rows[task_id] = new
        return new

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
    ) -> TaskRow:
        row = self.get(task_id)
        new = row.model_copy(
            update={
                "status": status,
                "completed_at": completed_at,
                "ingestion_run_id": ingestion_run_id or row.ingestion_run_id,
                "indicator_result_set_id": indicator_result_set_id
                or row.indicator_result_set_id,
                "report_run_id": report_run_id or row.report_run_id,
                "error": error,
            }
        )
        self._rows[task_id] = new
        return new

    def transition_ready(
        self, task_ids: list[TaskId], *, status: TaskStatus = "ready"
    ) -> None:
        for tid in task_ids:
            row = self.get(tid)
            if row.status == "pending":
                self._rows[tid] = row.model_copy(update={"status": status})

    def reconcile_orphaned(self) -> int:
        now = datetime.now(UTC)
        count = 0
        for tid, row in list(self._rows.items()):
            if row.status in ("pending", "ready", "running"):
                self._rows[tid] = row.model_copy(
                    update={
                        "status": "failed",
                        "completed_at": now,
                        "error": "orphaned",
                    }
                )
                count += 1
        return count

    def delete_for_project(self, project_id: ProjectId) -> None:
        if self._runs is None:
            return
        # Resolve the project's run ids via the bound run repo (public API),
        # then drop their tasks. Caller deletes the runs after.
        run_ids = {r.id for r in self._runs.list_for_project(project_id, limit=10**9)}
        for tid in [t for t, row in self._rows.items() if row.run_id in run_ids]:
            del self._rows[tid]
