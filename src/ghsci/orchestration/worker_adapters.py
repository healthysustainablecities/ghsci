"""Worker-side fakes that let the **unchanged** ``Orchestrator`` run inside the
apply worker subprocess without touching the global DB.

The worker owns only the project DB; it must not open the global DB (the API
process is its sole writer). So the orchestrator is constructed with:

- ``WorkerGlobalBackend`` in place of the real global backend — its ``.run`` /
  ``.task`` namespaces implement exactly the method surface the orchestrator's
  ``prepare()`` + ``dispatch()`` call, but instead of writing DuckDB they
  serialize each write as a ``worker_ipc`` event (to fd 3) and return a synthetic
  ``RunRow`` / ``TaskRow`` built from the call args. The API reader replays those
  events onto the real global DB.
- ``WorkerEventBus`` in place of the real cancellation flags — ``is_cancelled``
  reads a local flag set by the worker's SIGTERM handler, and
  ``clear_cancellation`` is a no-op.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ghsci.orchestration import worker_ipc
from ghsci.orchestration.worker_ipc import (
    RunComplete,
    RunRunning,
    TaskComplete,
    TaskDownloadProgress,
    TaskReady,
    TaskRunning,
    TasksPlanned,
    WorkerEvent,
)
from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IndicatorResultSetId,
    IngestionRunId,
    ProjectId,
    ReportRunId,
    RunId,
    ScenarioId,
    TaskId,
)
from ghsci.storage.interfaces.incident import FailureEnvelope
from ghsci.storage.interfaces.run import RunKind, RunProgressWriter, RunRow, RunStatus
from ghsci.storage.interfaces.task import (
    TaskProgressWriter,
    TaskRow,
    TaskStatus,
    TaskWrite,
)

Emit = Callable[[WorkerEvent], None]


def stream_emitter(stream: Any) -> Emit:
    """An ``Emit`` that writes events as JSON lines to ``stream`` (fd 3)."""

    def _emit(event: WorkerEvent) -> None:
        worker_ipc.emit(stream, event)

    return _emit


class _RunNamespace:
    def __init__(self, parent: WorkerGlobalBackend) -> None:
        self._p = parent

    def open_run(
        self,
        *,
        project_id: ProjectId,
        config_snapshot_id: ConfigSnapshotId,
        kind: RunKind,
        intent_json: dict[str, Any],
        scenario_id: ScenarioId | None,
        created_by: str,
        code_version: str,
        trace_context: str | None = None,
    ) -> RunRow:
        # The apply worker never opens runs: the API opens the run (via
        # open_apply_atomic) before spawning the worker and passes the run_row
        # into Orchestrator.prepare(). This half of the RunProgressWriter
        # contract is therefore unreachable in the worker; it exists only so the
        # stand-in satisfies the protocol the orchestrator depends on.
        raise NotImplementedError(
            "WorkerGlobalBackend cannot open runs; the API owns run creation "
            "(open_apply_atomic) and passes the run_row into Orchestrator.prepare()"
        )

    def get(self, run_id: RunId) -> RunRow:
        return self._p._run

    def mark_run_running(self, run_id: RunId, *, started_at: datetime) -> RunRow:
        self._p._run = self._p._run.model_copy(
            update={"status": "running", "started_at": started_at}
        )
        self._p._emit(RunRunning(run_id=run_id, started_at=started_at))
        return self._p._run

    def complete_run(
        self,
        run_id: RunId,
        *,
        status: RunStatus,
        completed_at: datetime,
        error: str | None = None,
        failure: FailureEnvelope | None = None,
    ) -> RunRow:
        self._p._run = self._p._run.model_copy(
            update={"status": status, "completed_at": completed_at, "error": error}
        )
        self._p._emit(
            RunComplete(
                run_id=run_id,
                status=status,
                completed_at=completed_at,
                error=error,
                failure=failure,
            )
        )
        return self._p._run


class _TaskNamespace:
    def __init__(self, parent: WorkerGlobalBackend) -> None:
        self._p = parent

    def bulk_insert_tasks(self, tasks: list[TaskWrite]) -> list[TaskRow]:
        now = datetime.now(UTC)
        rows: list[TaskRow] = []
        for w in tasks:
            completed = self._p._tasks.get(w.id)
            if completed is not None and completed.status == "succeeded":
                if (completed.run_id, completed.kind, completed.node_ref) != (
                    w.run_id,
                    w.kind,
                    w.node_ref,
                ):
                    raise ValueError("completed task does not match the resumed plan")
                rows.append(completed)
                continue
            row = TaskRow(
                id=w.id,
                run_id=w.run_id,
                kind=w.kind,
                node_ref=w.node_ref,
                depends_on_task_ids=list(w.depends_on_task_ids),
                status=w.status,
                created_at=now,
            )
            self._p._tasks[w.id] = row
            rows.append(row)
        self._p._emit(TasksPlanned(tasks=list(tasks)))
        return rows

    def get(self, task_id: TaskId) -> TaskRow:
        return self._p._tasks[task_id]

    def list_for_run(self, run_id: RunId) -> list[TaskRow]:
        """The tasks this process planned, from its own mirror.

        The worker has no database — it emits IPC events and keeps the rows it
        planned so it can project them back. Ordered by ``created_at`` to match
        the repository, though a single ``bulk_insert_tasks`` stamps them all
        alike.
        """
        return sorted(
            (row for row in self._p._tasks.values() if row.run_id == run_id),
            key=lambda row: row.created_at,
        )

    def transition_ready(
        self, task_ids: list[TaskId], *, status: TaskStatus = "ready"
    ) -> None:
        for tid in task_ids:
            self._p._tasks[tid] = self._p._tasks[tid].model_copy(
                update={"status": status}
            )
            self._p._emit(TaskReady(task_id=tid))

    def mark_task_running(self, task_id: TaskId, *, started_at: datetime) -> TaskRow:
        self._p._tasks[task_id] = self._p._tasks[task_id].model_copy(
            update={"status": "running", "started_at": started_at}
        )
        self._p._emit(TaskRunning(task_id=task_id, started_at=started_at))
        return self._p._tasks[task_id]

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
        failure: FailureEnvelope | None = None,
        performance_json: TaskPerformanceMetrics | None = None,
    ) -> TaskRow:
        self._p._tasks[task_id] = self._p._tasks[task_id].model_copy(
            update={
                "status": status,
                "completed_at": completed_at,
                "ingestion_run_id": ingestion_run_id,
                "indicator_result_set_id": indicator_result_set_id,
                "report_run_id": report_run_id,
                "error": error,
                "performance_json": performance_json,
            }
        )
        self._p._emit(
            TaskComplete(
                task_id=task_id,
                status=status,
                completed_at=completed_at,
                ingestion_run_id=ingestion_run_id,
                indicator_result_set_id=indicator_result_set_id,
                report_run_id=report_run_id,
                error=error,
                failure=failure,
                performance_json=performance_json,
            )
        )
        return self._p._tasks[task_id]


class WorkerGlobalBackend:
    """Stand-in for the global backend, used by the orchestrator in the worker.

    Holds an in-memory mirror of the run + task rows so it can return correct
    rows to the orchestrator while emitting one ``worker_ipc`` event per write.
    The API reader replays those events onto the real global DB. The initial
    ``run_row`` is built by the worker from the WorkerJob (the API already
    persisted the real run row via ``open_apply_atomic``).
    """

    def __init__(
        self,
        *,
        run_row: RunRow,
        emit: Emit,
        completed_tasks: list[TaskRow] | None = None,
    ) -> None:
        self._run = run_row
        completed = completed_tasks or []
        if any(t.run_id != run_row.id or t.status != "succeeded" for t in completed):
            raise ValueError("resume rows must be succeeded tasks of this run")
        self._tasks: dict[TaskId, TaskRow] = {t.id: t for t in completed}
        self._emit = emit
        # Typed as the orchestrator-facing progress-writer ports so mypy verifies
        # these worker stand-ins stay structurally in lockstep with the real
        # RunRepository / TaskRepository surfaces (a repo signature change now
        # fails the type-check instead of breaking the apply subprocess at runtime).
        self._run_ns = _RunNamespace(self)
        self.run: RunProgressWriter = self._run_ns
        # Concrete namespaces retained alongside the protocol-typed attributes:
        # the incident ports below pass `failure`, which deliberately does NOT
        # exist on TaskProgressWriter / RunProgressWriter — repositories must not
        # learn about incidents. Going through the concrete type keeps that
        # boundary intact instead of widening the protocol for one caller.
        self._task_ns = _TaskNamespace(self)
        self.task: TaskProgressWriter = self._task_ns

    def record_download_progress(
        self, task_id: TaskId, bytes_done: int, bytes_total: int | None
    ) -> None:
        self._emit(
            TaskDownloadProgress(
                task_id=task_id, bytes_done=bytes_done, bytes_total=bytes_total
            )
        )

    def complete_task_with_incident(
        self,
        task_id: Any,
        *,
        failure: FailureEnvelope,
        status: Any,
        completed_at: Any,
        ingestion_run_id: Any = None,
        indicator_result_set_id: Any = None,
        report_run_id: Any = None,
        error: str | None = None,
        performance_json: TaskPerformanceMetrics | None = None,
    ) -> Any:
        """Emit ONE event carrying both the terminal state and the failure.

        The worker cannot write the global database at all — the API process is
        its sole writer — so "atomic" here means "indivisible on the wire": the
        parent applies both halves in a single transaction when it handles the
        event. See ``worker_runner.apply_event``.
        """
        return self._task_ns.complete_task(
            task_id,
            status=status,
            completed_at=completed_at,
            ingestion_run_id=ingestion_run_id,
            indicator_result_set_id=indicator_result_set_id,
            report_run_id=report_run_id,
            error=error,
            failure=failure,
            performance_json=performance_json,
        )

    def complete_run_with_incident(
        self,
        run_id: Any,
        *,
        failure: FailureEnvelope,
        status: Any,
        completed_at: Any,
        error: str,
    ) -> Any:
        return self._run_ns.complete_run(
            run_id,
            status=status,
            completed_at=completed_at,
            error=error,
            failure=failure,
        )


class WorkerEventBus:
    """Stand-in for ``OrchestrationEventBus`` inside the worker.

    ``is_cancelled`` reflects a local flag the worker's SIGTERM handler sets via
    ``request_cancel``; the orchestrator's between-task poll then drives the
    cooperative cancel exactly as in-process.
    """

    def __init__(self) -> None:
        self._cancelled = threading.Event()

    def request_cancel(self, run_id: RunId | None = None) -> None:
        self._cancelled.set()

    def is_cancelled(self, run_id: RunId | None = None) -> bool:
        return self._cancelled.is_set()

    def clear_cancellation(self, run_id: RunId | None = None) -> None:
        return None


if TYPE_CHECKING:  # pragma: no cover - conformance is checked, never executed
    from ghsci.orchestration.events import CancellationSignal

    # This stand-in answers cancellation, which is all the orchestrator needs
    # from its bus.
    _worker_bus: CancellationSignal = WorkerEventBus()


__all__ = ["WorkerEventBus", "WorkerGlobalBackend", "stream_emitter"]
