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
from datetime import UTC, datetime

from ghsci.storage.interfaces.workflow import WorkflowRepository
from ghsci.workflow.engine import WorkflowExecutionEngine
from ghsci.workflow.publication import PhasePublisher
from ghsci.workflow.retry import DEFAULT_POLICY, RetryPolicy

_log = logging.getLogger("ghsci.workflow.recovery")


@dataclass
class ReconciliationReport:
    """What a sweep actually did. Logged and surfaced as metrics."""

    interrupted_tasks: int = 0
    requeued_tasks: int = 0
    failed_tasks: int = 0
    abandoned_phases: int = 0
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
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._workflows = workflows
        self._engine = engine
        self._publisher = publisher
        self._boot_id = boot_id
        self._policy = policy
        self._now = now

    def on_startup(
        self, *, project_ids: dict[str, str] | None = None
    ) -> ReconciliationReport:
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
        self._settle_abandoned_phases(report)
        self._resolve_publications(report, project_ids=project_ids)
        report.resumed_workflows = self._engine.resume_all()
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

    def _settle_abandoned_phases(self, report: ReconciliationReport) -> None:
        """Fail phases whose executor died with them.

        A phase left ``ready`` or ``running`` at startup has no executor: this
        deployment runs one API process, and it has just started. Nothing else
        settles it — ``advance`` reads a running phase as "something is working
        on this, its completion will call back", and for an abandoned phase
        that callback never comes. Observed exactly that way: an API restart
        mid-ingest left a workflow running forever with five succeeded tasks, a
        sixth requeued, and no process anywhere.

        Failed rather than relaunched, for now. Relaunching means re-planning
        onto the task rows that already exist, and the planner mints a fresh
        ``uuid4`` per task — so a second plan produces different ids for the
        same keys and cannot adopt the frontier the first one left. Making that
        work is real executor surgery (deterministic ids, an idempotent insert,
        and a dispatch loop that skips what already succeeded); failing here is
        the honest interim, because a visibly failed workflow can be re-run and
        a silently stuck one cannot.

        The re-run is cheaper than it looks: the succeeded tasks' output is
        already in the project database and the Tier-1 download cache is keyed
        by source identity, so nothing is re-fetched.
        """

        for workflow in self._workflows.list_non_terminal_workflows():
            for phase in self._workflows.list_phases(workflow.id):
                if phase.status not in ("ready", "running", "cancelling"):
                    continue
                self._workflows.complete_phase(
                    phase.id,
                    status="failed",
                    now=self._now(),
                    error="the process running this phase died; re-run to continue",
                )
                report.abandoned_phases += 1

    def _resolve_publications(
        self, report: ReconciliationReport, *, project_ids: dict[str, str] | None
    ) -> None:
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
        report.resolved_publications = self._publisher.reconcile(
            project_ids=project_ids
        )


__all__ = ["ReconciliationReport", "WorkflowReconciler"]
