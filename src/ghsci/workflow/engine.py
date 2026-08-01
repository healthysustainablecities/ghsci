"""The workflow execution engine.

One public operation, :meth:`WorkflowExecutionEngine.advance`, which is
**idempotent and driven entirely by stored state** (ADR 0003 §15). It is called
from workflow creation, from run finalization, from retry scheduling and from
startup and periodic reconciliation — five callers that can arrive at once and
must not race — so it takes no view of what "just happened" and reads
everything it needs from the control plane.

Correctness never depends on browser or process memory. A call that finds
nothing to do is free; a call that arrives twice does the work once.

Two claims, at different levels, doing different jobs:

* :meth:`~ghsci.storage.interfaces.workflow.WorkflowRepository.claim_task`
  decides who executes one task.
* ``claim_advance`` decides who *decides*. Without it, two task completions
  landing together would each read the same state, each conclude the phase is
  done, and each launch the next one. Task-level compare-and-set cannot prevent
  that, because the two callers are claiming different things.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage.interfaces.workflow import (
    TERMINAL_PHASE_STATUSES,
    TERMINAL_WORKFLOW_STATUSES,
    PhaseRunRow,
    WorkflowEventRepository,
    WorkflowRepository,
    WorkflowRunRow,
    WorkflowStatus,
)
from ghsci.workflow.registry import PhaseRegistry

_log = logging.getLogger("ghsci.workflow.engine")

# A phase that succeeded unlocks what follows. Everything else — failed,
# cancelled — stops the workflow, and `skipped`/`unavailable` are passed over
# without stopping it (ADR D6: there is no partial_success to reason about).
_UNLOCKS_DOWNSTREAM = frozenset({"succeeded"})
_PASSED_OVER = frozenset({"skipped", "unavailable"})


@dataclass(frozen=True)
class LaunchRequest:
    """What a phase launcher is handed. Deliberately small.

    The launcher's job is to start execution and return; everything about
    *whether* it should have been started was decided before this was built.
    """

    workflow: WorkflowRunRow
    phase: PhaseRunRow


PhaseLauncherFn = Callable[[LaunchRequest], None]


class WorkflowExecutionEngine:
    """Drives workflows forward from stored state."""

    def __init__(
        self,
        *,
        workflows: WorkflowRepository,
        events: WorkflowEventRepository,
        registry: PhaseRegistry,
        launch: PhaseLauncherFn,
        boot_id: str,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._workflows = workflows
        self._events = events
        self._registry = registry
        self._launch = launch
        self._boot_id = boot_id
        self._now = now

    # --- Public -----------------------------------------------------

    def advance(self, workflow_run_id: str) -> None:
        """Move ``workflow_run_id`` one step, if it is this caller's to move.

        Never raises for the ordinary "nothing to do" cases — a terminal
        workflow, a phase still running, or losing the claim — because four of
        the five callers are reacting to an event rather than asking a question.
        """

        workflow = self._workflows.get_workflow(workflow_run_id)
        if workflow is None:
            _log.warning("advance called for unknown workflow %s", workflow_run_id)
            return
        if workflow.status in TERMINAL_WORKFLOW_STATUSES:
            return

        with self._claim(workflow_run_id) as won:
            if not won:
                # Another caller is advancing this workflow right now. Returning
                # is correct and not a lost update: whoever holds the claim will
                # observe the same stored state this call would have.
                return
            self._advance_claimed(workflow_run_id)

    def resume_all(self) -> int:
        """Advance every non-terminal workflow. Startup and periodic sweep.

        Stale claims are cleared first: a claim held by a process that died
        would otherwise block its workflow forever, and the workflow would look
        merely slow rather than stuck.
        """

        cleared = self._workflows.clear_stale_advance_claims(
            current_boot_id=self._boot_id
        )
        if cleared:
            _log.info("cleared %d advancement claims from earlier boots", cleared)
        workflows = self._workflows.list_non_terminal_workflows()
        for workflow in workflows:
            try:
                self.advance(workflow.id)
            except Exception:
                # One wedged workflow must not stop the others from resuming.
                _log.exception("failed to resume workflow %s", workflow.id)
        return len(workflows)

    # --- Internals --------------------------------------------------

    @contextmanager
    def _claim(self, workflow_run_id: str) -> Iterator[bool]:
        token = str(uuid4())
        won = self._workflows.claim_advance(
            workflow_run_id, token=token, boot_id=self._boot_id, now=self._now()
        )
        try:
            yield won
        finally:
            if won:
                # Released even when the body raised. A claim leaked by an
                # exception is indistinguishable from one held by a dead
                # process, and only a restart would clear it.
                self._workflows.release_advance(workflow_run_id, token=token)

    def _advance_claimed(self, workflow_run_id: str) -> None:
        workflow = self._workflows.get_workflow(workflow_run_id)
        if workflow is None or workflow.status in TERMINAL_WORKFLOW_STATUSES:
            return
        phases = self._workflows.list_phases(workflow_run_id)

        # Something is still running: nothing to decide. Its completion will
        # call back here.
        if any(p.status in ("ready", "running", "cancelling") for p in phases):
            return

        if workflow.status == "cancelling":
            self._finish(workflow, status="cancelled")
            return

        last_terminal = self._last_terminal_phase(phases)
        if last_terminal is not None and last_terminal.status not in (
            _UNLOCKS_DOWNSTREAM | _PASSED_OVER
        ):
            # A failed or cancelled phase ends the workflow. Descendants are
            # NOT invalidated: invalidation follows successful publication, and
            # a failed rerun must leave the previous outputs current.
            self._finish(
                workflow,
                status="cancelled" if last_terminal.status == "cancelled" else "failed",
                error=last_terminal.error,
            )
            return

        if last_terminal is not None and workflow.stop_after_phase:
            self._finish(workflow, status="succeeded")
            return

        nxt = self._next_pending_phase(phases)
        if nxt is None:
            self._finish(workflow, status="succeeded")
            return

        self._start(workflow, nxt)

    def _last_terminal_phase(self, phases: list[PhaseRunRow]) -> PhaseRunRow | None:
        """The furthest phase that has finished, by plan position."""

        terminal = [p for p in phases if p.status in TERMINAL_PHASE_STATUSES]
        return max(terminal, key=lambda p: p.position) if terminal else None

    def _next_pending_phase(self, phases: list[PhaseRunRow]) -> PhaseRunRow | None:
        for phase in sorted(phases, key=lambda p: p.position):
            if phase.status in ("pending", "blocked"):
                return phase
        return None

    def _start(self, workflow: WorkflowRunRow, phase: PhaseRunRow) -> None:
        """Promote a phase to ``ready`` and hand it to its launcher.

        The launcher runs *after* the durable promotion, never inside it: a
        launcher that starts a subprocess and then fails to record it would
        leave an orphan doing real work with nothing tracking it.
        """

        definition = self._registry.get(phase.phase_key)
        if not definition.available:
            self._workflows.complete_phase(
                phase.id,
                status="unavailable",
                now=self._now(),
                error=definition.unavailable_reason,
            )
            self._event(workflow.id, "phase_skipped", phase_run_id=phase.id)
            self._advance_claimed(workflow.id)
            return

        if not self._workflows.set_phase_ready(phase.id):
            # Lost to a concurrent writer. Its advance() will pick this up.
            return

        if workflow.status == "pending":
            self._workflows.set_workflow_status(
                workflow.id,
                status="running",
                expected="pending",
                started_at=self._now(),
            )
            self._event(workflow.id, "workflow_started")

        self._event(workflow.id, "phase_ready", phase_run_id=phase.id)
        try:
            self._launch(LaunchRequest(workflow=workflow, phase=phase))
        except Exception as exc:
            # The phase is durably ready but nothing is running it. Failing it
            # here is what keeps the workflow from looking merely slow.
            _log.exception("launching phase %s failed", phase.phase_key)
            self._workflows.complete_phase(
                phase.id,
                status="failed",
                now=self._now(),
                error=f"launch failed: {type(exc).__name__}: {exc}",
            )
            self._event(workflow.id, "phase_failed", phase_run_id=phase.id)
            self._advance_claimed(workflow.id)

    def _finish(
        self,
        workflow: WorkflowRunRow,
        *,
        status: WorkflowStatus,
        error: str | None = None,
    ) -> None:
        # Compare-and-set on the status we read, so a workflow cancelled
        # between that read and this write is not silently marked succeeded.
        moved = self._workflows.set_workflow_status(
            workflow.id,
            status=status,
            expected=workflow.status,
            error=error,
            completed_at=self._now(),
        )
        if moved:
            self._event(workflow.id, f"workflow_{status}")

    def _event(self, workflow_run_id: str, event_type: str, **refs: Any) -> None:
        """Append a durable event. Never fatal.

        The event log is the source of truth for SSE, but a workflow that
        advanced correctly and failed to describe itself is still a workflow
        that advanced correctly.
        """

        try:
            self._events.append(
                workflow_run_id,
                event_type=event_type,
                payload={},
                now=self._now(),
                **refs,
            )
        except Exception:
            _log.debug(
                "event %s failed for %s", event_type, workflow_run_id, exc_info=True
            )


__all__ = ["LaunchRequest", "PhaseLauncherFn", "WorkflowExecutionEngine"]
