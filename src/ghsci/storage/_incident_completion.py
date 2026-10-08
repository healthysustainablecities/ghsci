"""Failure persistence shared by both global backends.

Each engine composes "record the incident, settle the task or run" the same way;
only the transaction primitive behind ``unit_of_work`` differs, so the
composition lives here once.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ReportRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.incident import (
    FailureEnvelope,
    IncidentRepository,
    IncidentWrite,
)
from ghsci.storage.interfaces.run import RunRepository, RunRow, RunStatus
from ghsci.storage.interfaces.task import TaskRepository, TaskRow, TaskStatus


class _GlobalRepositories(Protocol):
    run: RunRepository
    task: TaskRepository
    incident: IncidentRepository

    def unit_of_work(self) -> AbstractContextManager[None]: ...


class IncidentCompletionMixin:
    """``complete_task_with_incident`` / ``complete_run_with_incident`` for a
    global backend with ``run``, ``task`` and ``incident`` repositories."""

    def complete_task_with_incident(
        self: _GlobalRepositories,
        task_id: TaskId,
        *,
        failure: FailureEnvelope,
        status: TaskStatus,
        completed_at: datetime,
        ingestion_run_id: IngestionRunId | None = None,
        indicator_result_set_id: IndicatorResultSetId | None = None,
        report_run_id: ReportRunId | None = None,
        error: str | None = None,
        performance_json: TaskPerformanceMetrics | None = None,
    ) -> TaskRow:
        """Incident + terminal task state, in ONE transaction.

        Composing these as two calls would let a crash between them leave a
        ``failed`` task nobody can explain, or an incident whose run still looks
        in flight — precisely the partial state this port exists to prevent.

        Associations and ``code_version`` are read from the durable rows rather
        than taken from the envelope, which deliberately carries neither: one
        field, one source of truth.
        """
        task = self.task.get(task_id)
        run = self.run.get(task.run_id)
        with self.unit_of_work():
            self.incident.record(
                IncidentWrite.from_envelope(
                    failure,
                    project_id=str(run.project_id),
                    code_version=run.code_version,
                    run_id=str(task.run_id),
                    task_id=str(task_id),
                )
            )
            return self.task.complete_task(
                task_id,
                status=status,
                completed_at=completed_at,
                ingestion_run_id=ingestion_run_id,
                indicator_result_set_id=indicator_result_set_id,
                report_run_id=report_run_id,
                error=error,
                performance_json=performance_json,
            )

    def complete_run_with_incident(
        self: _GlobalRepositories,
        run_id: RunId,
        *,
        failure: FailureEnvelope,
        status: RunStatus,
        completed_at: datetime,
        error: str,
    ) -> RunRow:
        """Run-scoped equivalent, for failures with no task to attach to.

        An abnormal worker exit fails SEVERAL tasks at once, so no single one
        owns the crash; preparation and spawn failures have no task at all.
        """
        run = self.run.get(run_id)
        with self.unit_of_work():
            self.incident.record(
                IncidentWrite.from_envelope(
                    failure,
                    project_id=str(run.project_id),
                    code_version=run.code_version,
                    run_id=str(run_id),
                )
            )
            return self.run.complete_run(
                run_id, status=status, completed_at=completed_at, error=error
            )
