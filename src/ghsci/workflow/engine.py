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
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from ghsci.code_version import code_version
from ghsci.orchestration.worker_runner import ExecutionStoppingError
from ghsci.retrying import RetryPolicy, retry_transient
from ghsci.storage.errors import ProjectDbUnavailableError
from ghsci.storage.interfaces.workflow import (
    IN_FLIGHT_PHASE_STATUSES,
    TERMINAL_PHASE_STATUSES,
    TERMINAL_WORKFLOW_STATUSES,
    PhaseOutputRepository,
    PhaseRunRow,
    WorkflowRepository,
    WorkflowRunRow,
    WorkflowStatus,
)
from ghsci.workflow.publication import current_publication
from ghsci.workflow.registry import PhaseRegistry

_log = logging.getLogger("ghsci.workflow.engine")

# A phase that succeeded unlocks what follows. Everything else — failed,
# cancelled — stops the workflow, and `skipped`/`unavailable` are passed over
# without stopping it (ADR D6: there is no partial_success to reason about).
_UNLOCKS_DOWNSTREAM = frozenset({"succeeded"})
_PASSED_OVER = frozenset({"skipped", "unavailable"})
# A phase in flight holds the workflow: nothing after it is chosen until it
# settles. Shared by `_advance_claimed` and `capacity_block_reason` so the
# browser is told a phase is waiting for capacity only when the engine would
# actually be trying to start it.
_IN_FLIGHT = IN_FLIGHT_PHASE_STATUSES

# Relaunches of one durably-ready phase before it is failed as unexecutable.
# Durable (phase_runs.relaunch_attempts): a crash-looping deployment must not
# re-earn a fresh allowance every boot.
MAX_RELAUNCH_ATTEMPTS = 3

# How long publication waits out the project database's single-writer lock.
#
# The apply subprocess holds that lock, and `advance_on_terminal=not use_worker`
# already defers publication until the supervisor sees it exit. But `advance` has
# five callers — the periodic reconcile sweep and any client poll among them — so
# one can still arrive in the gap between the worker reporting terminal and the
# OS releasing its file lock. The window is sub-second; these attempts span ~8s.
#
# Full jitter rather than the linear ramp this used to use: several waiters can be
# in this loop for the same phase at once (the sweep and a poll), and backing off
# by identical amounts just makes them collide again on every attempt.
#
# ⚠️ Do not widen this ceiling without first moving the retry off the DB-gate
# thread. `advance` is reachable from a route running inside `gate.run`
# (`api/db_gate.py`), where sleeping holds one of the gate's execution slots
# against a 2s admission deadline — so a longer wait here starts rejecting
# unrelated requests.
PUBLISH_LOCK_POLICY = RetryPolicy(
    max_attempts=6,
    initial_delay_seconds=0.5,
    backoff_multiplier=1.6,
    maximum_delay_seconds=4.0,
    jitter=True,
)


class _PublicationDeferred:
    """Marker exists; reconciliation must finish the control-plane commit."""


_PUBLICATION_DEFERRED = _PublicationDeferred()


@dataclass(frozen=True)
class LaunchRequest:
    """What a phase launcher is handed. Deliberately small.

    The launcher's job is to start execution and return; everything about
    *whether* it should have been started was decided before this was built.
    """

    workflow: WorkflowRunRow
    phase: PhaseRunRow


PhaseLauncherFn = Callable[[LaunchRequest], None]
# Publishes one succeeded phase's output across both databases. Injected rather
# than constructed here: publication needs a marker repository per project,
# which means opening project databases — something the engine has no business
# knowing how to do.
PhasePublishFn = Callable[[WorkflowRunRow, PhaseRunRow], None]
# Whether the box can start this phase (by key) right now
# (``executor.max_concurrent_applies``). Per phase because only phases that
# spawn an apply worker spend a slot: the report phase runs in the API process
# and must not queue behind other projects' workers. Consulted BEFORE a phase
# is promoted to ``ready``, so a declined phase stays ``pending`` and is retried
# by the reconciliation sweep — queued, not failed, and no thread parked waiting.
#
# Arguments: the phase key, the workflow's project id, and the ids of projects
# this engine is launching a phase for right now. A launch is not yet a worker
# the supervisor can count, so without the last one two projects started in the
# same instant would each be admitted as if the other did not exist.
AdmitPhaseFn = Callable[[str, str, frozenset[str]], bool]
# Why the box declined, in words a person can act on ("3.2 GB free, each apply
# worker is budgeted 40.0 GB"). Consulted ONLY when ``admit`` says no, so the
# cost of composing it never lands on the admitting path. Given what ``admit``
# was given, so that it explains the same refusal.
AdmitReasonFn = Callable[[str, str, frozenset[str]], str]


def _always_admit(
    _phase_key: str, _project_id: str, _launching: frozenset[str]
) -> bool:
    return True


class WorkflowExecutionEngine:
    """Drives workflows forward from stored state."""

    def __init__(
        self,
        *,
        workflows: WorkflowRepository,
        registry: PhaseRegistry,
        launch: PhaseLauncherFn,
        boot_id: str,
        outputs: PhaseOutputRepository | None = None,
        publish: PhasePublishFn | None = None,
        admit: AdmitPhaseFn | None = None,
        admit_reason: AdmitReasonFn | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._code_version = code_version()
        self._workflows = workflows
        self._registry = registry
        self._launch = launch
        self._admit = admit if admit is not None else _always_admit
        self._admit_reason = admit_reason
        self._launching: Counter[str] = Counter()
        """Project ids with a launch in progress: admitted, not yet handed over
        to the supervisor. Guarded by ``_admit_lock``, which is held only while
        ``admit`` is asked: never across a launch or a publication."""
        self._admit_lock = threading.Lock()
        self._deferrals_reported: set[tuple[str, str]] = set()
        """(phase id, reason) already announced this boot. A deferred phase is
        retried on every sweep, and an unbounded warning per retry would bury
        the log it exists to make legible."""
        self._publish = publish
        self._boot_id = boot_id
        self._outputs = outputs
        self._now = now
        self._launched_phase_ids: set[str] = set()
        """Phase ids this boot handed to a launcher. The periodic sweep skips
        these: a ready phase we launched is (briefly) between durable promotion
        and the executor's own claim, not abandoned."""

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

    def relaunch_ready_phase(self, workflow_run_id: str) -> bool:
        """Relaunch a durably-ready phase that has no living executor.

        Called from startup recovery and from the periodic sweep (for phases
        this boot never handed to a launcher — see :meth:`has_launched`).
        Bounded by a durable attempt counter: a phase that cannot get an
        executor after ``MAX_RELAUNCH_ATTEMPTS`` tries is failed visibly
        rather than sitting ``ready`` forever with the workflow reporting
        ``running`` and every new workflow request rejected as a conflict.
        """

        workflow = self._workflows.get_workflow(workflow_run_id)
        if workflow is None or workflow.status in TERMINAL_WORKFLOW_STATUSES:
            return False
        if workflow.status == "cancelling":
            # Recovery settles a cancelling workflow's phases to cancelled;
            # never restart work the user asked to stop.
            return False
        with self._claim(workflow_run_id) as won:
            if not won:
                return False
            phases = self._workflows.list_phases(workflow_run_id)
            ready = [phase for phase in phases if phase.status == "ready"]
            if len(ready) != 1:
                return False
            phase = ready[0]
            admitted, _ = self._ask_admit(
                phase.phase_key, workflow.project_id, count_in=True
            )
            if not admitted:
                # At the ceiling. Checked before the attempt counter is
                # incremented, so a phase waiting for capacity does not spend
                # its three durable relaunches queueing.
                return False
            try:
                return self._relaunch_admitted(workflow, phase)
            finally:
                self._launch_over(workflow.project_id)

    def _relaunch_admitted(self, workflow: WorkflowRunRow, phase: PhaseRunRow) -> bool:
        attempts = self._workflows.increment_relaunch_attempts(phase.id)
        if attempts > MAX_RELAUNCH_ATTEMPTS:
            _log.error(
                "phase %s could not get an executor after %d relaunches",
                phase.phase_key,
                attempts - 1,
            )
            self._workflows.complete_phase(
                phase.id,
                status="failed",
                now=self._now(),
                error=(f"no executor could be started after {attempts - 1} relaunches"),
            )
            self._advance_claimed(workflow.id)
            return False
        self._launched_phase_ids.add(phase.id)
        try:
            self._launch(LaunchRequest(workflow=workflow, phase=phase))
        except Exception as exc:
            # A failed recovery spawn must not abort startup or leave a
            # durably-ready phase with no executor. Settle it exactly like
            # the ordinary launch path, then let the engine close the
            # workflow from stored state.
            _log.exception("relaunching phase %s failed", phase.phase_key)
            self._workflows.complete_phase(
                phase.id,
                status="failed",
                now=self._now(),
                error=f"relaunch failed: {type(exc).__name__}: {exc}",
            )
            self._advance_claimed(workflow.id)
            return False
        return True

    def has_launched(self, phase_run_id: str) -> bool:
        """Whether this boot handed ``phase_run_id`` to a launcher."""

        return phase_run_id in self._launched_phase_ids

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

        # A phase that waits for a launcher has nobody to acknowledge a cancel.
        if workflow.status == "cancelling":
            for phase in phases:
                if phase.status == "ready" and not self.has_launched(phase.id):
                    self._workflows.complete_phase(
                        phase.id, status="cancelled", now=self._now()
                    )
            phases = self._workflows.list_phases(workflow_run_id)

        # Something is still running: nothing to decide. Its completion will
        # call back here.
        if any(p.status in _IN_FLIGHT for p in phases):
            return

        # Before anything downstream is chosen — and before a cancellation is
        # honoured. Publication is what makes an output current and marks
        # descendants stale; a phase that succeeded just as the cancel landed
        # produced a complete output, and finishing the workflow first would
        # drop that output forever (publication_status would stay not_required,
        # which the reconciler never revisits).
        unpublished = self._publish_succeeded(workflow, phases)
        if isinstance(unpublished, _PublicationDeferred):
            # The project marker committed but the SQLite half did not. The
            # reconciler owns that recoverable gap; downstream must wait.
            return

        if workflow.status == "cancelling":
            # Any publish error was logged and the phase marked; the user's
            # cancellation is the workflow's outcome either way — nothing was
            # made current that a rerun would not redo.
            self._invalidate_partial_applies(workflow, phases)
            self._restore_temporary_invalidations(workflow)
            self._finish(workflow, status="cancelled")
            return

        if unpublished is not None:
            # A phase whose output never published produced nothing anything
            # can use — no output row, no current pointer, no invalidation —
            # so reporting the workflow succeeded would be a lie about the one
            # thing the caller asked for. The phase keeps its succeeded status
            # and its tasks; only the workflow is failed, and the next run
            # re-runs the phase because nothing was ever made current.
            self._invalidate_partial_applies(workflow, phases)
            self._restore_temporary_invalidations(workflow)
            self._finish(workflow, status="failed", error=unpublished)
            return

        last_terminal = self._last_terminal_phase(phases)
        if last_terminal is not None and last_terminal.status not in (
            _UNLOCKS_DOWNSTREAM | _PASSED_OVER
        ):
            # A failed same-input run restores the descendants it held back; when
            # it also invalidated data preparation (a refresh that had started),
            # freshness blocks them behind it anyway. Input/source changes are
            # permanent invalidations and the repository deliberately leaves
            # those stale.
            self._invalidate_partial_applies(workflow, phases)
            self._restore_temporary_invalidations(workflow)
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

    def _invalidate_partial_applies(
        self, workflow: WorkflowRunRow, phases: list[PhaseRunRow]
    ) -> None:
        """Stop vouching for an output that what is served no longer matches.

        Data preparation commits loader by loader, so a run on CHANGED inputs that
        fails, is cancelled, or finishes without publishing may already have
        rewritten part of the store (it is invalidated even when it stopped before
        its first write: one cheap re-run, since the loaders rehydrate): the output
        published for the previous inputs no longer describes it. Left current,
        reverting the draft made the old fingerprint match again and the phase was
        skipped, so indicators ran on a store that was part new, part old and were
        published as if it were the old one.

        A run on the SAME inputs by the SAME code rewrites the same data from the
        same pinned sources, so the published output still holds and nothing is
        invalidated. Another version of the app may write other data from them (a new
        grid drops every layer of the old one), so the run must have been both created
        and finished by the version that created the output's run: a run taken up again
        after an update has two. The version is the commit, so any update counts, and
        uncommitted edits in a development checkout do not. Nor does a region file
        edited in place: its path is the input, so a stopped rerun that read the new
        content keeps the output.

        A source REFRESH (``check_for_updates`` / ``force_redownload``) re-reads
        upstreams that may have moved under an unchanged fingerprint, so once its
        phase has started it gets no such shortcut: "possibly refreshed" is not
        "current". With unchanged inputs, a phase that never started keeps the output:
        it wrote nothing.

        Indicator computation follows the same rule: its results go live before the
        phase ends, so a run on changed inputs that dies in between may have
        replaced them. Phases that change nothing readers see until they are published
        (reports) are untouched.
        """
        if self._outputs is None:
            return
        for phase in phases:
            unfinished = phase.status in ("failed", "cancelled") or (
                phase.status == "succeeded" and phase.publication_status != "published"
            )
            if not unfinished:
                continue
            definition = self._registry.get(
                phase.phase_key, version=phase.phase_version
            )
            if not definition.changes_what_is_served:
                continue
            current = self._outputs.get_current(
                workflow.project_id, workflow.scenario_key, phase.phase_key
            )
            if current is None or current.stale_since is not None:
                continue
            published = current_publication(
                self._outputs,
                self._workflows,
                workflow.project_id,
                phase.phase_key,
                workflow.scenario_key,
            )
            same_code = published is not None and (
                published.workflow.code_version
                == workflow.code_version
                == self._code_version
            )
            # ponytail: "started" stands in for "rewrote". The control plane keeps no
            # per-loader write marker, so a refresh or another version whose loaders
            # only rehydrated is invalidated too (one cheap re-run); stamping the phase
            # at a loader's first write would let that case keep serving.
            writes_the_same = phase.started_at is None or (
                workflow.source_update_mode == "use_available" and same_code
            )
            if (
                writes_the_same
                and phase.desired_input_fingerprint == current.input_fingerprint
            ):
                continue
            self._outputs.invalidate_current(
                workflow.project_id,
                workflow.scenario_key,
                phase.phase_key,
                now=self._now(),
                reason="partial_apply",
            )

    def _restore_temporary_invalidations(self, workflow: WorkflowRunRow) -> None:
        # Optional only to keep the pure engine usable by narrow unit tests and
        # embedders that do not expose serving projections. The application
        # always injects the repository.
        if self._outputs is None:
            return
        self._outputs.restore_workflow_invalidations(workflow.id, now=self._now())

    def _publish_succeeded(
        self, workflow: WorkflowRunRow, phases: list[PhaseRunRow]
    ) -> str | _PublicationDeferred | None:
        """Publish every succeeded phase that has not published yet.

        Returns the error of the first phase that could not publish, or
        ``None`` when they all did.

        Driven by ``publication_status`` rather than by "the phase that just
        finished", because ``advance`` is not told what happened — it reads
        state. That is also what makes it idempotent: a phase already published
        is skipped, so the five callers can all arrive.

        Recovery splits by *where* the failure landed. Everything from the
        marker onward is the recoverable half and belongs to
        :meth:`PhasePublisher.reconcile`, which finishes a control-plane write
        the marker proves was intended. A failure before the marker published
        nothing at all, so there is nothing to finish and re-running the phase
        is the honest repair — reported here rather than retried, because a
        terminal workflow never calls ``advance`` again and a retry that only
        happens while the workflow is alive is not a retry.
        """

        if self._publish is None:
            return None
        for phase in sorted(phases, key=lambda p: p.position):
            if phase.status != "succeeded" or phase.publication_status == "published":
                continue
            if phase.publication_status == "failed":
                # The reconciler exhausted its retries (or an earlier attempt
                # already settled this). Retrying here would reopen the exact
                # loop the durable bound exists to close.
                return f"publishing {phase.phase_key} failed after repeated attempts"
            try:
                self._publish_waiting_for_lock(workflow, phase)
            except Exception as exc:
                _log.exception(
                    "publishing phase %s of workflow %s failed",
                    phase.phase_key,
                    workflow.id,
                )
                fresh = self._workflows.get_phase(phase.id)
                if fresh is not None and fresh.publication_status == "marker_committed":
                    # The project database holds the output; only the
                    # control-plane half is missing. That gap is recoverable
                    # and belongs to the reconciler.
                    return _PUBLICATION_DEFERRED
                # `pending` (or anything earlier) means the marker itself never
                # committed: nothing was published, nothing is recoverable, and
                # deferring would hand a deterministic failure to a 2s retry
                # loop with no exit. Fail visibly; a re-run republishes.
                self._workflows.set_publication_status(phase.id, status="failed")
                return (
                    f"publishing {phase.phase_key} failed: {type(exc).__name__}: {exc}"
                )
        return None

    def _publish_waiting_for_lock(
        self, workflow: WorkflowRunRow, phase: PhaseRunRow
    ) -> None:
        """Publish one phase, waiting out the project database's writer lock.

        One failure here is documented transient: ``ProjectDbUnavailableError``,
        "the apply worker still owns this project, try shortly", at whichever
        depth it surfaced.

        The caller's fail-fast branch assumes the opposite — that a pre-marker
        failure is deterministic and worth reporting rather than retrying. For
        every other exception that holds. For this one it does not, and the cost
        of being wrong is the whole phase: a real Reykjavik run lost 36 minutes of
        *successful* data preparation because publication arrived a moment before
        the worker let go, and a Ljubljana run did the same via the lease gate.

        Bounded and narrow on purpose. A lock that outlives these attempts is no
        longer the exit race — it is an orphaned worker, which is a real failure
        and should be reported as one.
        """
        assert self._publish is not None
        publish = self._publish

        def attempt_publish() -> None:
            publish(workflow, phase)

        retry_transient(
            attempt_publish,
            policy=PUBLISH_LOCK_POLICY,
            retry_on=(ProjectDbUnavailableError,),
            on_retry=lambda attempt, _exc, delay: _log.warning(
                "publishing phase %s: project database still locked, "
                "attempt %d of %d; retrying in %.2fs",
                phase.phase_key,
                attempt,
                PUBLISH_LOCK_POLICY.max_attempts,
                delay,
                extra={
                    "event": "publish_waiting_for_project_lock",
                    "component": "workflow",
                    "operation": phase.phase_key,
                    "retryable": True,
                },
            ),
        )

    def _last_terminal_phase(self, phases: list[PhaseRunRow]) -> PhaseRunRow | None:
        """The furthest phase that has finished, by plan position."""

        terminal = [p for p in phases if p.status in TERMINAL_PHASE_STATUSES]
        return max(terminal, key=lambda p: p.position) if terminal else None

    def _next_pending_phase(self, phases: list[PhaseRunRow]) -> PhaseRunRow | None:
        for phase in sorted(phases, key=lambda p: p.position):
            if phase.status in ("pending", "blocked"):
                return phase
        return None

    def _ask_admit(
        self, phase_key: str, project_id: str, *, count_in: bool
    ) -> tuple[bool, frozenset[str]]:
        """Ask ``admit``; with ``count_in``, an admitted project is recorded as
        launching in the same step, and the caller owes :meth:`_launch_over`.

        Also returns the launching set ``admit`` saw, for the reason."""
        with self._admit_lock:
            launching = frozenset(self._launching)
            admitted = self._admit(phase_key, project_id, launching)
            if admitted and count_in:
                self._launching[project_id] += 1
        return admitted, launching

    def _launch_over(self, project_id: str) -> None:
        with self._admit_lock:
            self._launching[project_id] -= 1
            if self._launching[project_id] <= 0:
                del self._launching[project_id]

    def _resolve_admit_reason(
        self, phase_key: str, project_id: str, launching: frozenset[str]
    ) -> str:
        """The configured admission reason, or a usable stand-in.

        Shared by the deferral log and by ``capacity_block_reason`` so an
        operator reading the server log and a user reading the browser see the
        same sentence — two wordings of the same condition is how they end up
        disagreeing about whether anything is wrong.
        """
        try:
            return (
                self._admit_reason(phase_key, project_id, launching)
                if self._admit_reason is not None
                else "the apply concurrency ceiling is reached"
            )
        except Exception:  # noqa: BLE001 - a broken reason must not break waiting
            return "capacity unavailable (reason unavailable)"

    def capacity_block_reason(
        self, project_id: str, phases: list[PhaseRunRow]
    ) -> str | None:
        """Why the next phase of this project's workflow cannot start right
        now, or ``None``.

        Asks only about the phase the engine would start next, and only when
        nothing is in flight. A phase queued behind a running one is waiting
        its turn, not for capacity: asking about the box there told a user
        whose indicators were running that their report was "waiting for
        capacity" whenever another project held the other worker slot.

        Recomputed rather than read back from the last ``phase_deferred``
        warning: the warning records why a phase was refused when the sweep
        last ran, and a client showing "waiting" needs to know whether that is
        still true. A phase deferred at 99% disk and a phase deferred because
        another apply is running are the same row in the timeline, and only
        the first is the user's to fix.
        """
        if any(p.status in _IN_FLIGHT for p in phases):
            return None
        nxt = self._next_pending_phase(phases)
        if nxt is None:
            return None
        admitted, launching = self._ask_admit(nxt.phase_key, project_id, count_in=False)
        if admitted:
            return None
        return self._resolve_admit_reason(nxt.phase_key, project_id, launching)

    def _report_deferral(
        self,
        workflow: WorkflowRunRow,
        phase: PhaseRunRow,
        launching: frozenset[str],
    ) -> None:
        """Announce a capacity deferral once per (phase, reason) per boot.

        The warning is what someone reading the server log sees; a client
        polling the workflow asks :meth:`capacity_block_reason` instead. Never
        fatal — a phase that could not describe why it is waiting is still a
        phase that is waiting.
        """
        reason = self._resolve_admit_reason(
            phase.phase_key, workflow.project_id, launching
        )
        key = (phase.id, reason)
        if key in self._deferrals_reported:
            return
        self._deferrals_reported.add(key)
        _log.warning(
            "phase %s of workflow %s is waiting for capacity: %s",
            phase.phase_key,
            workflow.id,
            reason,
            extra={"event": "phase_deferred", "component": "workflow_engine"},
        )

    def _start(self, workflow: WorkflowRunRow, phase: PhaseRunRow) -> None:
        """Promote a phase to ``ready`` and hand it to its launcher.

        The launcher runs *after* the durable promotion, never inside it: a
        launcher that starts a subprocess and then fails to record it would
        leave an orphan doing real work with nothing tracking it.
        """

        # A workflow executes the implementation it pinned, never whichever
        # version happens to be current after a deployment.
        definition = self._registry.get(phase.phase_key, version=phase.phase_version)
        if not definition.available:
            self._workflows.complete_phase(
                phase.id,
                status="unavailable",
                now=self._now(),
                error=definition.unavailable_reason,
            )
            self._advance_claimed(workflow.id)
            return

        admitted, launching = self._ask_admit(
            phase.phase_key, workflow.project_id, count_in=True
        )
        if not admitted:
            # The box cannot carry another apply worker. Leave the phase
            # exactly as it is — pending, workflow status untouched — and let
            # the reconciliation sweep promote it when a slot frees.
            # Deliberately BEFORE set_phase_ready: a phase promoted and then
            # not launched is the "durably ready with no executor" state, which
            # burns relaunch attempts and eventually fails a workflow that was
            # only ever waiting its turn.
            #
            # SAY SO. This used to return with nothing but a debug line, and a
            # workflow parked here is indistinguishable from a hung one: no
            # warning, no status change, no error. A box whose free disk sat just
            # under one worker's scratch budget refused every promotion for
            # hours and reported nothing (measured: 39.9 GB free against a
            # 40 GB budget => capacity 0).
            self._report_deferral(workflow, phase, launching)
            return
        try:
            self._launch_admitted(workflow, phase)
        finally:
            self._launch_over(workflow.project_id)

    def _launch_admitted(self, workflow: WorkflowRunRow, phase: PhaseRunRow) -> None:
        if not self._workflows.set_phase_ready(phase.id):
            # A cancel arrived since this pass read the workflow: publishing can
            # wait minutes for the project database. Settle it here. Otherwise
            # another writer took the phase, and its advance() goes on from there.
            current = self._workflows.get_workflow(workflow.id)
            if current is not None and current.status == "cancelling":
                self._advance_claimed(workflow.id)
            return

        if workflow.status == "pending":
            self._workflows.set_workflow_status(
                workflow.id,
                status="running",
                expected="pending",
                started_at=self._now(),
            )

        self._launched_phase_ids.add(phase.id)
        try:
            self._launch(LaunchRequest(workflow=workflow, phase=phase))
        except ExecutionStoppingError:
            # The API is stopping, which says nothing about the run: the phase is
            # left as it is, and startup recovery launches it.
            return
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
        self._workflows.set_workflow_status(
            workflow.id,
            status=status,
            expected=workflow.status,
            error=error,
            completed_at=self._now(),
        )


__all__ = ["LaunchRequest", "PhaseLauncherFn", "WorkflowExecutionEngine"]
