"""``TaskRepository`` — orchestration ``tasks`` lifecycle.

Per ``docs/architecture/12_ORCHESTRATION.md`` "Task model". One row
per orchestration step (loader transformation_step, indicator
compute, materialize). The orchestrator persists the full task DAG
upfront at apply-time, then transitions rows through their lifecycle
as workers dispatch them.

Cross-DB references on ``ingestion_run_id`` /
``indicator_result_set_id`` are application-level identifiers, not
DB-enforced FKs (rows live in the per-project DB).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    ReportRunId,
    RunId,
    TaskId,
)

TaskKind = Literal["loader_step", "indicator_compute", "materialize"]
TaskStatus = Literal[
    "pending",
    "ready",
    "running",
    "succeeded",
    "failed",
    "skipped",
    "cancelled",
]


class TaskRow(BaseModel):
    """One row from ``tasks``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: TaskId
    run_id: RunId
    kind: TaskKind
    node_ref: str
    depends_on_task_ids: list[TaskId] = []
    status: TaskStatus
    ingestion_run_id: IngestionRunId | None = None
    indicator_result_set_id: IndicatorResultSetId | None = None
    report_run_id: ReportRunId | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: str | None = None
    attempt: int = 1
    performance_json: TaskPerformanceMetrics | None = None
    created_at: datetime


class TaskWrite(BaseModel):
    """Input for ``bulk_insert_tasks``. ``id`` is caller-allocated so
    DAG edges (``depends_on_task_ids``) can reference siblings within
    the same insert batch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: TaskId
    run_id: RunId
    kind: TaskKind
    node_ref: str
    depends_on_task_ids: list[TaskId] = []
    status: TaskStatus = "pending"
    required: bool = True
    """Whether phase success depends on this task (ADR D6). Optional tasks
    that fail become warnings on a succeeded phase, not phase failures."""


class TaskProgressWriter(Protocol):
    """The task-lifecycle write/read surface the orchestrator drives — a narrow
    subset of :class:`TaskRepository`. Both the real repository and the worker's
    in-process ``_TaskNamespace`` stand-in satisfy it structurally, so the
    orchestrator depends on this minimal contract, not the full repository
    (Interface Segregation). ``TaskRepository`` inherits it, so these signatures
    live in one place."""

    def bulk_insert_tasks(self, tasks: list[TaskWrite]) -> list[TaskRow]:
        """Persist a batch of pending/ready tasks. Atomic on DuckDB."""
        ...

    def get(self, task_id: TaskId) -> TaskRow:
        """Return one row; raise ``NotFoundError`` on miss."""
        ...

    def mark_task_running(
        self, task_id: TaskId, *, started_at: datetime
    ) -> TaskRow: ...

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
        """Transition to a terminal status. The cross-DB id is
        recorded so the run-detail UI can link to the ingestion_run
        / result_set row in the per-project DB."""
        ...

    def transition_ready(
        self, task_ids: list[TaskId], *, status: TaskStatus = "ready"
    ) -> None:
        """Bulk-promote pending tasks (called when their predecessors
        all reach ``succeeded``)."""
        ...

    def list_for_run(self, run_id: RunId) -> list[TaskRow]:
        """All tasks for a run, ordered by ``created_at`` ASC.

        On the progress surface rather than only on the full repository
        because the crash path drives it: when a worker dies without reporting,
        the supervisor enumerates the run's tasks to fail whatever was still in
        flight. Declaring it here is what makes a progress backend that cannot
        answer a type error rather than a swallowed ``AttributeError``.
        """
        ...


class TaskRepository(TaskProgressWriter, Protocol):
    """Lifecycle for the global ``tasks`` table."""

    def reconcile_orphaned(self) -> int:
        """Flip every ``pending``/``ready``/``running`` task to
        ``failed`` with ``error='orphaned'``. Pairs with
        ``RunRepository.reconcile_orphaned`` for app-startup cleanup
        of runs whose dispatch thread died. Idempotent."""
        ...

    def delete_for_project(self, project_id: ProjectId) -> None:
        """Delete every task belonging to ``project_id``'s runs (project
        deletion cascade). Idempotent. Must run **before**
        ``RunRepository.delete_for_project`` — task → run mapping needs the
        ``runs`` rows to still exist."""
        ...
