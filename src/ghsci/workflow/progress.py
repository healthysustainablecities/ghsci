"""The orchestrator's progress port, backed by the workflow model.

This is the cutover's hinge, and it is deliberately an *adapter* rather than a
rewrite of the executor.

``OrchestrationProgressBackend`` is the swappable seam the architecture already
committed to — ``12_ORCHESTRATION.md`` says a different backend "replaces
in_process.py behind this same protocol", and this is that. The orchestrator and
the worker's event replay keep writing ``run`` and ``task`` progress exactly as
they do today; what changes is where those writes land.

The mapping is one-to-one because the models line up:

    a run   ==  the phase run that owns this execution
    a task  ==  a task run inside it

There is no second id space. The orchestrator's ``task_id`` **is** the
``task_run_id``, so nothing has to be correlated afterwards. What the adapter
supplies is the one thing the executor genuinely does not know: which phase run
it is executing, which came from the workflow that planned it.

Why not repoint the executor directly: the executor is ~40 modules of dispatch,
failure cascade, cancellation and lineage that are correct and heavily tested,
and none of that logic changes under the workflow model. Rewriting it to say
``phase_run`` instead of ``run`` would be a very large diff whose only effect is
renaming, with every one of those behaviours re-verified for nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.performance import TaskPerformanceMetrics
from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    ReportRunId,
    RunId,
    TaskId,
    new_row_id,
)
from ghsci.storage.interfaces.incident import FailureEnvelope
from ghsci.storage.interfaces.run import RunProgressWriter, RunRow, RunStatus
from ghsci.storage.interfaces.task import (
    TaskProgressWriter,
    TaskRow,
    TaskStatus,
    TaskWrite,
)
from ghsci.storage.interfaces.workflow import (
    PhaseRunRow,
    TaskRunRow,
    WorkflowRepository,
)

# How a run's terminal status maps onto a phase's. `partial_success` is the
# interesting one: the phase vocabulary deliberately has no such value (ADR D6),
# because optional-task failures are warnings on a succeeded phase. Collapsing
# it here is what keeps that promise while the executor still produces it.
_log = logging.getLogger("ghsci.workflow.progress")

_RUN_TO_PHASE: dict[str, str] = {
    "pending": "pending",
    "running": "running",
    "succeeded": "succeeded",
    "partial_success": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}


class WorkflowProgressBackend:
    """Adapts ``OrchestrationProgressBackend`` onto one phase run."""

    def __init__(
        self,
        *,
        workflows: WorkflowRepository,
        phase: PhaseRunRow,
        project_id: str,
        config_snapshot_id: str | None,
        code_version: str,
        incidents: Any | None = None,
        on_phase_terminal: Callable[[str], None] | None = None,
        advance_on_terminal: bool = True,
    ) -> None:
        self._workflows = workflows
        self._phase = phase
        self._project_id = project_id
        self._config_snapshot_id = config_snapshot_id
        self._code_version = code_version
        # The incident repository, when there is one. The worker's stand-in has
        # no global database, so the two *_with_incident ports have to tolerate
        # its absence rather than assuming a writer exists.
        self._incidents = incidents
        # Fired once, after the phase's terminal state is durable.
        #
        # This is where workflow advancement belongs, and the reason it is
        # here rather than inside finalize_run: the phase becoming terminal
        # IS the event, and this adapter is the only thing that knows a run
        # completing means a phase completed. finalize_run would have to be
        # taught about workflows to do the same job.
        self._on_phase_terminal = on_phase_terminal
        # Whether *this* adapter fires it, or something else does later.
        #
        # A subprocess phase reports RunComplete and then takes its time
        # exiting, and until it has exited it still holds the project
        # database's exclusive writer lock. Everything advancement does next
        # wants that database — publication writes the marker into it, and the
        # in-process indicator phase opens it — so advancing on the report
        # rather than on the exit fails with `DbLockedError`. Verified: it
        # does, on the first chain that got far enough to try.
        #
        # So for the worker path the supervisor fires it from on_exit, after
        # the process is reaped. The in-process path has no such gap and fires
        # here, where the phase's terminal write just committed.
        self._advance_on_terminal = advance_on_terminal
        self._run = _RunNamespace(self)
        self._task = _TaskNamespace(self)

    def advance_now(self) -> None:
        """Fire the advancement hook. For whoever owns the deferred case."""

        if self._on_phase_terminal is None:
            return
        try:
            self._on_phase_terminal(self._phase.id)
        except Exception:
            # The phase is terminal either way. A failed advance is
            # recoverable — reconciliation resumes non-terminal workflows —
            # whereas raising would corrupt a finalization path that is
            # best-effort by design.
            _log.exception("advancing after phase %s failed", self._phase.id)

    # Typed against the ports rather than ``Any``. These namespaces are the
    # whole reason the executor could be repointed at the workflow model, and
    # while they were ``Any`` nothing checked they still answered it — a method
    # the crash path needed was simply absent, and the AttributeError landed in
    # a best-effort ``except`` where it read as a logging problem.
    @property
    def run(self) -> RunProgressWriter:
        return self._run

    @property
    def task(self) -> TaskProgressWriter:
        return self._task

    @property
    def phase_run_id(self) -> str:
        return self._phase.id

    def record_download_progress(
        self, task_id: TaskId, bytes_done: int, bytes_total: int | None
    ) -> None:
        """Keep the latest byte count of the download ``task_id`` waits on, for
        the workflow panel."""
        self._workflows.record_task_download(
            str(task_id), bytes_done=bytes_done, bytes_total=bytes_total
        )

    # --- Incident-atomic ports --------------------------------------

    def complete_task_with_incident(
        self,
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
        self._record_incident(failure, task_run_id=str(task_id))
        return self._task.complete_task(
            task_id,
            status=status,
            completed_at=completed_at,
            ingestion_run_id=ingestion_run_id,
            indicator_result_set_id=indicator_result_set_id,
            report_run_id=report_run_id,
            error=error or failure.technical_summary,
            performance_json=performance_json,
        )

    def complete_run_with_incident(
        self,
        run_id: RunId,
        *,
        failure: FailureEnvelope,
        status: RunStatus,
        completed_at: datetime,
        error: str,
    ) -> RunRow:
        self._record_incident(failure)
        return self._run.complete_run(
            run_id, status=status, completed_at=completed_at, error=error
        )

    def _record_incident(
        self, failure: FailureEnvelope, *, task_run_id: str | None = None
    ) -> None:
        if self._incidents is None:
            return
        from ghsci.storage.interfaces.incident import IncidentWrite

        self._incidents.record(
            IncidentWrite.from_envelope(
                failure,
                project_id=self._project_id,
                code_version=self._code_version,
                run_id=self._phase.id,
                task_id=task_run_id,
            )
        )

    # --- Row projection ---------------------------------------------

    def _as_run_row(self, phase: PhaseRunRow) -> RunRow:
        """Present a phase run in the shape the executor expects.

        ``kind`` is the phase key, which is why the two vocabularies could be
        aligned at all: the old run kinds were renamed to the phase names
        before any of this, so nothing here has to translate them.
        """

        return RunRow(
            id=RunId(_uuid(phase.id)),
            project_id=_uuid(self._project_id),
            config_snapshot_id=_uuid(self._config_snapshot_id or str(uuid4())),
            kind=phase.phase_key,  # type: ignore[arg-type]
            intent_json={},
            scenario_id=None,
            status=_PHASE_TO_RUN.get(phase.status, "running"),  # type: ignore[arg-type]
            started_at=phase.started_at,
            completed_at=phase.completed_at,
            error=phase.error,
            created_by="workflow",
            code_version=self._code_version,
            trace_context=None,
            created_at=phase.created_at,
        )

    def _as_task_row(self, task: TaskRunRow) -> TaskRow:
        # Completion stores one canonical reference; recover its typed port
        # field on reads too, so a relaunched executor can adopt finished work.
        reference = (
            _uuid(task.canonical_output_reference)
            if task.canonical_output_reference is not None
            else None
        )
        return TaskRow(
            id=TaskId(_uuid(task.id)),
            run_id=RunId(_uuid(self._phase.id)),
            kind=task.task_kind,  # type: ignore[arg-type]
            node_ref=task.node_ref,
            depends_on_task_ids=[],
            status=task.status,  # type: ignore[arg-type]
            ingestion_run_id=(
                IngestionRunId(reference)
                if reference is not None and task.task_kind == "loader_step"
                else None
            ),
            indicator_result_set_id=(
                IndicatorResultSetId(reference)
                if reference is not None and task.task_kind == "indicator_compute"
                else None
            ),
            report_run_id=(
                ReportRunId(reference)
                if reference is not None and task.task_kind == "materialize"
                else None
            ),
            started_at=task.started_at,
            completed_at=task.completed_at,
            error=task.error,
            performance_json=task.performance_json,
            attempt=max(1, task.current_attempt_number),
            created_at=task.created_at,
        )


# The executor's statuses are a superset in one direction and a subset in the
# other, so both maps exist rather than one being inverted: `succeeded` has two
# possible run-side origins and inverting would have to pick one.
_PHASE_TO_RUN: dict[str, str] = {
    "pending": "pending",
    "blocked": "pending",
    "ready": "pending",
    "running": "running",
    "succeeded": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
    "cancelling": "running",
    "skipped": "cancelled",
    "unavailable": "cancelled",
}


class _RunNamespace:
    """``backend.run``, writing to the phase run."""

    def __init__(self, parent: WorkflowProgressBackend) -> None:
        self._p = parent

    def open_run(self, **kwargs: Any) -> RunRow:
        """The phase run already exists — the workflow created it.

        Called only by the executor's self-open path, which production does not
        use (the route opens the row first and passes it in). Returning the
        existing phase keeps that path working without letting it mint a second
        execution record.
        """

        return self._p._as_run_row(self._p._phase)

    def mark_run_running(self, run_id: RunId, *, started_at: datetime) -> RunRow:
        self._p._workflows.claim_phase_start(
            self._p._phase.id,
            now=started_at,
            fingerprint=self._p._phase.desired_input_fingerprint,
        )
        return self._p._as_run_row(self._refreshed())

    def complete_run(
        self,
        run_id: RunId,
        *,
        status: RunStatus,
        completed_at: datetime,
        error: str | None = None,
    ) -> RunRow:
        # A run that ended `partial_success` had optional tasks fail. The
        # phase records those as warnings rather than a status, which is the
        # whole reason `partial_success` does not exist here — and the durable
        # task rows, not the aggregate status, say which ones and how many.
        warnings = [
            task.task_key
            for task in self._p._workflows.list_tasks(self._p._phase.id)
            if not task.required and task.status in ("failed", "skipped")
        ]
        self._p._workflows.complete_phase(
            self._p._phase.id,
            status=_RUN_TO_PHASE.get(status, "failed"),  # type: ignore[arg-type]
            now=completed_at,
            error=error,
            warning_count=len(warnings),
            warning_summary_json=(
                {"optional_tasks_not_succeeded": sorted(warnings)} if warnings else None
            ),
        )
        # After the durable write, never before: a workflow advanced on a
        # phase whose terminal state had not committed would plan its successor
        # against state a crash could still undo.
        if self._p._advance_on_terminal:
            self._p.advance_now()
        return self._p._as_run_row(self._refreshed())

    def get(self, run_id: RunId) -> RunRow:
        return self._p._as_run_row(self._refreshed())

    def _refreshed(self) -> PhaseRunRow:
        return self._p._workflows.get_phase(self._p._phase.id) or self._p._phase


class _TaskNamespace:
    """``backend.task``, writing to task runs."""

    def __init__(self, parent: WorkflowProgressBackend) -> None:
        self._p = parent

    def bulk_insert_tasks(self, tasks: list[TaskWrite]) -> list[TaskRow]:
        """Persist the planned DAG, edges included.

        The edges are the point (ADR D5): they are what recovery reads instead
        of asking the registry what depends on what today.
        """

        if not tasks:
            # An empty replan against a non-empty durable DAG would silently
            # bypass the plan-immutability guard below (the repository cannot
            # check it — with no rows it has no phase id to look up), and the
            # phase would then "succeed" with its original tasks still pending.
            if self._p._workflows.list_tasks(self._p._phase.id):
                raise ValueError(
                    "replanned task DAG is empty but durable tasks exist; "
                    "bump the phase implementation version before changing "
                    "its plan"
                )
            return []
        now = datetime.now(UTC)
        rows = [
            TaskRunRow(
                id=str(task.id),
                phase_run_id=self._p._phase.id,
                task_key=task.node_ref,
                task_kind=task.kind,
                node_ref=task.node_ref,
                # The planner decides (ADR D6): loaders are required, indicator
                # failures are warnings on a succeeded phase.
                required=task.required,
                status="pending",
                created_at=now,
            )
            for task in tasks
        ]
        edges = [
            (str(task.id), str(dep))
            for task in tasks
            for dep in task.depends_on_task_ids
        ]
        self._p._workflows.create_tasks(rows, edges)
        # The rows as persisted, per the port. Nothing reads them today — the
        # orchestrator discards the result — but returning None while the
        # contract promised rows is the kind of quiet divergence that only
        # surfaces when someone finally does.
        return [self._p._as_task_row(row) for row in rows]

    def get(self, task_id: TaskId) -> TaskRow:
        return self._p._as_task_row(self._find(str(task_id)))

    def transition_ready(
        self, task_ids: list[TaskId], *, status: str = "ready"
    ) -> None:
        # Promotion is computed from the persisted edges rather than applied
        # blindly, so a resumed phase and a fresh one reach the same frontier.
        self._p._workflows.promote_ready_tasks(self._p._phase.id)

    def mark_task_running(self, task_id: TaskId, *, started_at: datetime) -> TaskRow:
        self._p._workflows.claim_task(
            str(task_id),
            attempt_id=str(new_row_id()),
            token=str(uuid4()),
            boot_id="in-process",
            now=started_at,
        )
        return self._p._as_task_row(self._find(str(task_id)))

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
        current = self._p._workflows.get_current_attempt(str(task_id))
        reference = ingestion_run_id or indicator_result_set_id or report_run_id
        if current is None:
            # The task never ran, so there is no attempt to fence on. This is
            # the cascade: a failed loader marks every dependent `skipped`, and
            # none of them was ever claimed. Sending those through the fenced
            # path matched no attempt, dropped the write, and still returned a
            # projected row — so the orchestrator believed it had settled them
            # while the rows stayed `pending` for good.
            self._p._workflows.settle_unstarted_task(
                str(task_id), status=status, now=completed_at, error=error
            )
        else:
            self._p._workflows.complete_task(
                str(task_id),
                status=status,
                # The token of the attempt that currently owns the task. A
                # delayed reply from a superseded attempt must not overwrite the
                # one that replaced it.
                token=current.execution_token,
                now=completed_at,
                canonical_output_reference=str(reference) if reference else None,
                error=error,
                performance_json=performance_json,
            )
        return self._p._as_task_row(self._find(str(task_id)))

    def list_for_run(self, run_id: RunId) -> list[TaskRow]:
        """Every task of this phase.

        The supervisor calls this when a worker dies without reporting, to fail
        whatever was still in flight. Without it the call raised
        ``AttributeError`` into a best-effort ``except`` that swallowed it, so a
        crashed phase — the case subprocess isolation exists for — left all its
        tasks non-terminal.

        ``run_id`` is the phase run, which is the only run this adapter has;
        it is accepted for the port's shape and not used, exactly as
        ``_RunNamespace.get`` does.
        """
        return [
            self._p._as_task_row(task)
            for task in self._p._workflows.list_tasks(self._p._phase.id)
        ]

    def _find(self, task_run_id: str) -> TaskRunRow:
        # One row, not the phase's whole task list. Every transition lands here
        # and the orchestrator makes three per task, so scanning the list made a
        # phase cost O(tasks²) rows to read back what it had just written.
        task = self._p._workflows.get_task(task_run_id)
        if task is None:
            raise LookupError(f"unknown task run {task_run_id}")
        return task


def _uuid(value: str) -> Any:
    from uuid import UUID

    return UUID(value)


__all__ = ["WorkflowProgressBackend"]
