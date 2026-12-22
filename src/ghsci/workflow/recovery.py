"""Startup and periodic reconciliation.

Replaces the blanket orphan sweep, which was a single
``UPDATE ... WHERE status IN ('pending','running')`` with no predicate on
project, host or age — so restarting the API failed every in-flight run
regardless of who owned it or whether its work had actually finished.

Recovery here is *evidence-based* (ADR 0003 §19). Every non-terminal row is
resolved by asking something that knows: which process owned the attempt, what
the project database recorded, and whether the retry policy allows another go.

Two sweeps with different jobs:

* :meth:`WorkflowReconciler.on_startup` — everything non-terminal is by
  definition from a dead process, because this deployment runs one API process
  and it has just started.
* :meth:`WorkflowReconciler.periodically` — the same process is still alive, so
  it may only act on things the clock decides: retries whose backoff elapsed.
  It must **not** interrupt attempts, because a live in-process indicator
  attempt is indistinguishable from an abandoned one without a heartbeat.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from ghsci.storage.interfaces.workflow import (
    IN_FLIGHT_PHASE_STATUSES,
    WorkflowRepository,
    WorkflowRunRow,
)
from ghsci.workflow.engine import WorkflowExecutionEngine
from ghsci.workflow.publication import PhasePublisher
from ghsci.workflow.retry import DEFAULT_POLICY, RetryPolicy

_log = logging.getLogger("ghsci.workflow.recovery")

# How long the periodic sweep watches a phase sit `ready` before calling it
# stranded. A launched phase stays `ready` until its executor claims it
# (ready -> running): at most 5.6 s across 80 local phases (2026-10-11). Inside
# that window a second API process on the same control plane — whose
# launched-set cannot know what another process launched — relaunched the phase
# and ran it twice.
STRANDED_READY_GRACE = timedelta(seconds=60)


@dataclass
class ReconciliationReport:
    """What a sweep actually did. Logged and surfaced as metrics."""

    interrupted_tasks: int = 0
    requeued_tasks: int = 0
    failed_tasks: int = 0
    abandoned_phases: int = 0
    relaunched_phases: int = 0
    promoted_retries: int = 0
    resolved_publications: int = 0
    resumed_workflows: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def touched_anything(self) -> bool:
        return any(
            (
                self.interrupted_tasks,
                self.requeued_tasks,
                self.failed_tasks,
                self.abandoned_phases,
                self.relaunched_phases,
                self.promoted_retries,
                self.resolved_publications,
                self.resumed_workflows,
            )
        )


class WorkflowReconciler:
    """Brings persisted workflow state back to something executable."""

    def __init__(
        self,
        *,
        workflows: WorkflowRepository,
        engine: WorkflowExecutionEngine,
        publisher: PhasePublisher | None = None,
        boot_id: str,
        policy: RetryPolicy = DEFAULT_POLICY,
        is_project_busy: Callable[[str], bool] = lambda _project_id: False,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._workflows = workflows
        self._engine = engine
        self._publisher = publisher
        self._boot_id = boot_id
        self._policy = policy
        # Whether some other process owns a project's database. Injected because
        # this module knows about the control plane, not about files or DuckDB.
        # Defaults to "never busy", which is the pre-lease behaviour and keeps
        # every test app that builds a reconciler directly working unchanged.
        self._is_project_busy = is_project_busy
        self._now = now
        self._ready_since: dict[str, datetime] = {}
        """When this sweep first saw each un-launched phase `ready`."""

    def on_startup(self) -> ReconciliationReport:
        """Recover work abandoned by a previous process.

        Ordered so each step can rely on the previous one. Attempts are settled
        before publications, because a phase whose tasks are still nominally
        running is not one whose output should be published; and publications
        are settled before workflows resume, because a workflow that advances
        first would decide the phase failed and stop, discarding an output the
        project database already holds.
        """

        report = ReconciliationReport()
        self._settle_interrupted_attempts(report)
        abandoned = self._settle_abandoned_phases(report)
        self._resolve_publications(report)
        report.resumed_workflows = self._engine.resume_all()
        for workflow in abandoned:
            # Its worker outlived the API that started it. The sweep relaunches
            # the phase once the project is free.
            if self._is_project_busy(workflow.project_id):
                continue
            if self._engine.relaunch_ready_phase(workflow.id):
                report.relaunched_phases += 1
        if report.touched_anything:
            _log.info("startup reconciliation: %s", report)
        return report

    def periodically(self) -> ReconciliationReport:
        """The safety net for anything a signal failed to deliver.

        Deliberately narrow. The only thing this process can know without a
        heartbeat is that a retry's backoff has elapsed — an in-process
        indicator attempt that is genuinely running looks exactly like one that
        was abandoned, and interrupting it would kill live work.
        """

        report = ReconciliationReport()
        report.promoted_retries = len(
            self._workflows.promote_due_retries(now=self._now())
        )
        self._resolve_publications(report)
        self._relaunch_abandoned_ready(report)
        report.resumed_workflows = self._engine.resume_all()
        return report

    # --- Internals --------------------------------------------------

    def _settle_interrupted_attempts(self, report: ReconciliationReport) -> None:
        """Mark attempts from earlier boots interrupted, then settle their tasks.

        An interrupted attempt is the recoverable-worker-crash case, which the
        retry policy treats as transient: the work did not fail, the process
        carrying it died. So the task is requeued while attempts remain rather
        than being failed outright — the old sweep failed it unconditionally,
        which is what made a restart destroy in-flight work.
        """

        task_ids = self._workflows.interrupt_attempts_from_earlier_boots(
            current_boot_id=self._boot_id, now=self._now()
        )
        report.interrupted_tasks = len(task_ids)

        for task_id in task_ids:
            attempt = self._workflows.get_current_attempt(task_id)
            attempt_number = attempt.attempt_number if attempt else 1
            requeue = attempt_number < self._policy.max_attempts
            moved = self._workflows.resolve_interrupted_task(
                task_id,
                requeue=requeue,
                now=self._now(),
                error=(
                    None
                    if requeue
                    else "the process running this task died and its attempts "
                    "are exhausted"
                ),
            )
            if not moved:
                # Already terminal: the task completed before its owner died and
                # the completion landed. Nothing to recover.
                continue
            if requeue:
                report.requeued_tasks += 1
            else:
                report.failed_tasks += 1

    def _settle_abandoned_phases(
        self, report: ReconciliationReport
    ) -> list[WorkflowRunRow]:
        """Return phases whose executor died to ``ready`` for relaunch.

        A phase left ``ready`` or ``running`` at startup has no executor: this
        deployment runs one API process, and it has just started. Nothing else
        settles it — ``advance`` reads a running phase as "something is working
        on this, its completion will call back", and for an abandoned phase
        that callback never comes. Observed exactly that way: an API restart
        mid-ingest left a workflow running forever with five succeeded tasks, a
        sixth requeued, and no process anywhere.

        A **cancelling** workflow's phases are settled to ``cancelled``
        instead, never reset: the user asked for the work to stop, and a
        restart between the cancel request and the executor's own settle must
        not resurrect it. ``resume_all`` then finishes the workflow cancelled
        (publishing any phase that had already fully succeeded first).

        Task ids are deterministic within a phase and DAG insertion is
        idempotent, so the relaunched executor adopts the existing task rows
        and opens new fenced attempts for interrupted tasks.
        """

        workflows_to_relaunch: list[WorkflowRunRow] = []
        for workflow in self._workflows.list_non_terminal_workflows():
            for phase in self._workflows.list_phases(workflow.id):
                if phase.status not in IN_FLIGHT_PHASE_STATUSES:
                    continue
                if workflow.status == "cancelling" or phase.status == "cancelling":
                    # Either the workflow is being cancelled or the executor
                    # died mid-cancel of this phase; both mean the work must
                    # not restart.
                    if self._workflows.complete_phase(
                        phase.id,
                        status="cancelled",
                        now=self._now(),
                        error="cancelled before a restart; not resumed",
                    ):
                        report.abandoned_phases += 1
                    continue
                if self._workflows.reset_phase_for_resume(phase.id):
                    if workflow not in workflows_to_relaunch:
                        workflows_to_relaunch.append(workflow)
                    report.abandoned_phases += 1
        return workflows_to_relaunch

    def _relaunch_abandoned_ready(self, report: ReconciliationReport) -> None:
        """Repair a durably-ready phase this boot never handed to a launcher.

        Startup recovery misses one case: a relaunch that lost its claim (or
        found two ready phases) returned ``False`` and was never retried,
        stranding the workflow ``running`` with no executor and every new
        workflow request rejected as a conflict. This runs every sweep, so the
        repair is continuous — and it is safe against the steady-state window
        between promotion and executor claim because the engine remembers which
        phases this boot launched, and ``relaunch_ready_phase`` re-checks
        everything under the advancement claim with a durable attempt bound.

        A phase this boot did not launch is relaunched only after it has stayed
        ``ready`` for :data:`STRANDED_READY_GRACE`, which covers one launched by
        another process on the same control plane. Timed from this sweep's
        first sighting, not from promotion: an observer that arrives late (or
        restarts) only waits longer, never relaunches sooner.
        """

        now = self._now()
        ready_since: dict[str, datetime] = {}
        for workflow in self._workflows.list_non_terminal_workflows():
            if workflow.status == "cancelling":
                continue
            # A project whose database is owned by somebody else has an executor,
            # or is a second away from having one — it is not abandoned. Relaunching
            # into that would fail on the lock AND consume one of the three durable
            # relaunch attempts, so a worker that merely outlived an API restart
            # could burn the allowance and fail the phase outright. Skipping costs
            # nothing: the next sweep is two seconds away.
            if self._is_project_busy(workflow.project_id):
                continue
            for phase in self._workflows.list_phases(workflow.id):
                if phase.status != "ready" or self._engine.has_launched(phase.id):
                    continue
                since = ready_since[phase.id] = self._ready_since.get(phase.id, now)
                if now - since < STRANDED_READY_GRACE:
                    continue
                if self._engine.relaunch_ready_phase(workflow.id):
                    report.relaunched_phases += 1
        # Only phases still ready carry their clock: one that left `ready` and
        # comes back (a later reset) starts a fresh grace.
        self._ready_since = ready_since

    def _resolve_publications(self, report: ReconciliationReport) -> None:
        if self._publisher is None:
            unresolved = self._workflows.list_unresolved_publications()
            if unresolved:
                # Loud rather than silent: an unfinished publication means a
                # project database holds an output the control plane does not
                # know about, and its descendants look current when they are not.
                report.notes.append(
                    f"{len(unresolved)} unresolved publications and no publisher "
                    "configured"
                )
                _log.warning(report.notes[-1])
            return
        report.resolved_publications = self._publisher.reconcile()


__all__ = ["ReconciliationReport", "WorkflowReconciler"]
