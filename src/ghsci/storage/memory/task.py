"""In-memory ``TaskRepository``."""

from __future__ import annotations

from datetime import UTC, datetime

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ReportRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.task import TaskRow, TaskStatus, TaskWrite


class InMemoryTaskRepository:
    def __init__(self) -> None:
        self._rows: dict[TaskId, TaskRow] = {}

    def bulk_insert_tasks(self, tasks: list[TaskWrite]) -> list[TaskRow]:
        out: list[TaskRow] = []
        now = datetime.now(UTC)
        for write in tasks:
            row = TaskRow(
                id=write.id,
                run_id=write.run_id,
                kind=write.kind,
                node_ref=write.node_ref,
                depends_on_task_ids=list(write.depends_on_task_ids),
                status=write.status,
                created_at=now,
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
