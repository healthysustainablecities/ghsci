"""API-side consumption of apply-worker IPC events.

The apply worker (``worker.py``) runs the pipeline in a separate process and
reports progress as ``worker_ipc`` events over fd 3. This module turns each event
back into the global-DB write the API process must perform (it is the sole writer
of the global DB) and republishes the matching SSE event to the in-memory
``OrchestrationEventBus`` — so ``GET /runs/{id}`` polling and ``/events`` SSE
behave exactly as they did when the orchestrator ran in-process.

``apply_event`` is the pure, testable core (Tier-2 replay test drives it). The
subprocess spawn + fd-3 reader thread + lifecycle (``spawn_worker`` /
``WorkerHandle``) are added in the next step and build on this function.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci.diagnostics_log import BoundedRotatingWriter
from ghsci.orchestration.events import publish_run_status, publish_task_transition
from ghsci.orchestration.resource_budget import (
    WorkerResourceBudget,
    WorkerResourceSample,
    allocated_tree_bytes,
    sample_worker,
)
from ghsci.orchestration.run_finalize import finalize_run
from ghsci.orchestration.worker_ipc import (
    Heartbeat,
    LogEvent,
    RunComplete,
    RunRunning,
    TaskComplete,
    TaskReady,
    TaskRunning,
    TasksPlanned,
    WorkerEvent,
    WorkerJob,
    read_events,
)
from ghsci.storage.ids import RunId
from ghsci.storage.interfaces.backend import OrchestrationProgressBackend
from ghsci.storage.interfaces.run import RunStatus

_log = logging.getLogger("ghsci.orchestration.worker_runner")

_NON_TERMINAL_TASK = ("pending", "ready", "running")

# How long a timed-out worker gets to honour SIGTERM before SIGKILL. Generous
# enough for a cooperative shutdown to finish the task it is on and write its
# outcomes; anything longer just extends how long the project stays locked by a
# process that has already blown its ceiling.
_TIMEOUT_KILL_GRACE_S = 30.0

_HEARTBEAT_STALE_S = 120.0
"""How long a worker may go without a heartbeat before it is presumed wedged.

The worker beats every ``_HEARTBEAT_INTERVAL_S`` (10 s) from a daemon thread,
so twelve missed beats is not a slow phase — it is a process that stopped
running Python. That happens: a DuckDB internal error left an index lock held
and the worker hung in native code, silent, until the 7200 s wall-clock ceiling
fired and SIGTERM was ignored because the cancel flag is only polled between
tasks. Two hours to report a failure the first second already knew about.

Deliberately generous against the 10 s beat, because the cost of being wrong is
killing a healthy run. The wall-clock ceiling stays as the outer bound; this
only closes the gap between "wedged" and "noticed"."""
_SHUTDOWN_REAP_TIMEOUT_S = 30.0
_IN_PROCESS_SHUTDOWN_TIMEOUT_S = 30.0


def apply_event(
    event: WorkerEvent, *, backend: OrchestrationProgressBackend, bus: Any | None
) -> RunStatus | None:
    """Apply one worker event to the real global ``backend`` and publish SSE on
    ``bus`` (may be ``None`` in tests without an SSE surface).

    Returns the terminal ``RunStatus`` when the event is a ``RunComplete``
    (so the caller knows a clean terminal was reached), else ``None``.
    """

    if isinstance(event, TasksPlanned):
        backend.task.bulk_insert_tasks(event.tasks)
        return None
    if isinstance(event, RunRunning):
        backend.run.mark_run_running(event.run_id, started_at=event.started_at)
        publish_run_status(bus, event.run_id, "running")
        return None
    if isinstance(event, TaskReady):
        backend.task.transition_ready([event.task_id])
        publish_task_transition(bus, backend.task.get(event.task_id))
        return None
    if isinstance(event, TaskRunning):
        row = backend.task.mark_task_running(event.task_id, started_at=event.started_at)
        publish_task_transition(bus, row)
        return None
    if isinstance(event, TaskComplete):
        # Two branches, one difference: whether the event carried a failure. The
        # incident and the terminal state must land in ONE transaction, so the
        # port owns the pair rather than the caller composing them — a crash
        # between two separate writes is exactly the partial state the combined
        # event exists to prevent.
        #
        # Durably idempotent, not a no-op: the incident insert deduplicates on
        # its worker-minted id, but a replayed event still re-completes the task
        # and may republish SSE.
        if event.failure is not None:
            row = backend.complete_task_with_incident(
                event.task_id,
                failure=event.failure,
                status=event.status,
                completed_at=event.completed_at,
                ingestion_run_id=event.ingestion_run_id,
                indicator_result_set_id=event.indicator_result_set_id,
                report_run_id=event.report_run_id,
                error=event.error,
                performance_json=event.performance_json,
            )
        else:
            row = backend.task.complete_task(
                event.task_id,
                status=event.status,
                completed_at=event.completed_at,
                ingestion_run_id=event.ingestion_run_id,
                indicator_result_set_id=event.indicator_result_set_id,
                report_run_id=event.report_run_id,
                error=event.error,
                performance_json=event.performance_json,
            )
        # SSE publication stays OUTSIDE the durable write in both branches: a
        # failed publish must never roll back a persisted terminal state.
        publish_task_transition(bus, row)
        return None
    if isinstance(event, RunComplete):
        # Through the shared finalizer, not straight at the backend. This is the
        # NORMAL subprocess completion path, and while it hand-rolled the
        # terminal trio itself, ``finalize_run`` was reached only when a run
        # crashed — so anything hooked there would have fired on failure and not
        # on success (ADR 0003 D9).
        #
        # ``completed_at`` comes from the event: the worker's own timestamp, not
        # the moment the parent got round to reading its pipe.
        return finalize_run(
            run_repo=backend.run,
            bus=bus,
            run_id=event.run_id,
            status=event.status,
            error=event.error,
            failure=event.failure,
            incident_backend=backend,
            completed_at=event.completed_at,
        )
    if isinstance(event, LogEvent):
        _log.log(
            logging.WARNING if event.level in ("warning", "error") else logging.INFO,
            "data-preparation worker[pid=%s]: %s",
            event.pid,
            event.message,
        )
        return None
    # Heartbeat carries no durable state, so there is nothing to apply here.
    # The handle records it (see WorkerHandle._run) — liveness belongs to the
    # thing that owns the process, not to the event replayer.
    return None


class WorkerHandle:
    """Owns one data-preparation worker subprocess and its fd-3 reader thread.

    The reader thread applies each event to the real global ``backend`` and
    republishes SSE on ``bus`` via :func:`apply_event`. When the worker's pipe
    reaches EOF the handle waits for the process to exit; if no terminal
    ``run_complete`` was seen (crash / SIGSEGV / nonzero exit) it marks the run +
    its non-terminal tasks ``failed`` so the API never strands a ``running`` run.
    """

    def __init__(
        self,
        *,
        run_id: RunId,
        proc: subprocess.Popen[bytes],
        read_fd: int,
        backend: OrchestrationProgressBackend,
        bus: Any | None,
        on_done: Callable[[WorkerHandle], None] | None = None,
        liveness_write_fd: int | None = None,
        project_id: Any | None = None,
        log_writer: BoundedRotatingWriter | None = None,
        diagnostics_log_uri: str | None = None,
        timeout_s: float | None = None,
        resource_budget: WorkerResourceBudget | None = None,
        scratch_root: Path | None = None,
    ) -> None:
        self.run_id = run_id
        # Wall-clock ceiling. Without one, a loader wedged on a socket with
        # no read deadline hangs its run forever and only an API restart
        # recovers it — the run stays 'running' and nothing surfaces why.
        self._timeout_s = timeout_s
        self._timer: threading.Timer | None = None
        self._resource_budget = resource_budget or WorkerResourceBudget()
        self._scratch_root = scratch_root
        self._scratch_baseline = (
            allocated_tree_bytes(scratch_root) if scratch_root is not None else 0
        )
        self._resource_stop = threading.Event()
        self._resource_monitor: threading.Thread | None = None
        self._resource_lock = threading.Lock()
        self._resource_sample = WorkerResourceSample(rss_bytes=0, scratch_bytes=0)
        self._termination_reason: str | None = None
        self._started_at = datetime.now(UTC)
        """Spawn time, the liveness baseline before the first heartbeat."""
        self.last_heartbeat_at: datetime | None = None
        """When this worker last reported being alive.

        The distinction reconciliation needs: a loader can legitimately run
        for fifteen minutes without producing a task transition, so silence
        on the event stream is not evidence of death — but silence on the
        heartbeat is."""
        # Carried so the crash path can build a run-scoped incident: a worker
        # that dies before reporting has no task to attach one to, and the parent
        # is the only side that still knows which project and log it belonged to.
        self.project_id = project_id
        self.diagnostics_log_uri = diagnostics_log_uri
        self._log_writer = log_writer
        self._pump: threading.Thread | None = None
        self._proc = proc
        self._read_fd = read_fd
        # Write end of the parent-liveness pipe (see spawn_worker). The API holds it
        # open for the worker's lifetime; closing it (here, on finish, or when the
        # API process dies) sends the worker's watchdog EOF. None on the in-process
        # / test path.
        self._liveness_write_fd = liveness_write_fd
        self._backend = backend
        self._bus = bus
        self._on_done = on_done
        self.terminal_status: RunStatus | None = None
        self.completed = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"data-preparation-worker-{run_id}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()
        if self._timeout_s:
            # Cooperative first: SIGTERM the process group so the worker's
            # handler flips the cancel flag and its tasks record truthful
            # outcomes. ``_on_timeout`` escalates to SIGKILL itself if that is
            # ignored — it cannot be left to the EOF-driven ``_finish``, which a
            # worker wedged in a syscall never reaches.
            self._timer = threading.Timer(self._timeout_s, self._on_timeout)
            self._timer.daemon = True
            self._timer.start()
        # Unconditional now: the monitor enforces heartbeat liveness as well as
        # the resource ceilings, and a deployment that budgets neither RAM nor
        # scratch still needs a wedged worker noticed.
        self._resource_monitor = threading.Thread(
            target=self._monitor_resources,
            name=f"apply-resource-{self.run_id}",
            daemon=True,
        )
        self._resource_monitor.start()
        if self._log_writer is not None and self._proc.stdout is not None:
            self._pump = threading.Thread(
                target=self._pump_output, name=f"apply-log-{self.run_id}", daemon=True
            )
            self._pump.start()

    def _on_timeout(self) -> None:
        """Fired by the timer thread when the run outlived its ceiling."""
        if self._proc.poll() is not None:
            return  # finished between the timer firing and this running
        _log.error(
            "data-preparation run %s exceeded its %ss ceiling; terminating",
            self.run_id,
            self._timeout_s,
        )
        self._terminate_for(
            f"worker wall-clock budget exceeded: limit={self._timeout_s}s"
        )
        # SIGTERM only flips a cancel flag the orchestrator polls BETWEEN tasks —
        # the worker's handler deliberately does not exit — so a process wedged
        # inside one never sees it, never closes its IPC pipe, and never reaches
        # ``_finish``. Without escalating here the ceiling is advisory, and the
        # project's ownership lease stays held until the API restarts. Blocking
        # is free: this is the timer's own daemon thread. ``completed`` is set by
        # ``_finish``, so a worker that does shut down cooperatively still wins.
        if not self.completed.wait(_TIMEOUT_KILL_GRACE_S):
            _log.error(
                "data-preparation run %s ignored SIGTERM after %ss; killing its "
                "process group",
                self.run_id,
                _TIMEOUT_KILL_GRACE_S,
            )
            self.kill()

    def _monitor_resources(self) -> None:
        """Sample resource ownership until exit and enforce hard ceilings."""
        budget = self._resource_budget
        while not self._resource_stop.wait(budget.poll_interval_s):
            if self._proc.poll() is not None or self.terminal_status is not None:
                return
            silent_for = self._heartbeat_silence_s()
            if silent_for is not None and silent_for > _HEARTBEAT_STALE_S:
                stale_reason = (
                    "worker stopped reporting liveness: no heartbeat for "
                    f"{silent_for:.0f}s (limit={_HEARTBEAT_STALE_S}s)"
                )
                _log.error("data-preparation run %s %s", self.run_id, stale_reason)
                self._terminate_for(stale_reason)
                if not self.completed.wait(_TIMEOUT_KILL_GRACE_S):
                    self.kill()
                return
            raw = sample_worker(
                self.pid, self._scratch_root or Path("/__ghsci_no_scratch__")
            )
            sample = WorkerResourceSample(
                rss_bytes=raw.rss_bytes,
                scratch_bytes=max(0, raw.scratch_bytes - self._scratch_baseline),
            )
            with self._resource_lock:
                self._resource_sample = sample
            reason: str | None = None
            if budget.memory_bytes and sample.rss_bytes > budget.memory_bytes:
                reason = (
                    "worker memory budget exceeded: "
                    f"rss={sample.rss_bytes} limit={budget.memory_bytes} bytes"
                )
            elif budget.scratch_bytes and sample.scratch_bytes > budget.scratch_bytes:
                reason = (
                    "worker scratch budget exceeded: "
                    f"allocated={sample.scratch_bytes} limit={budget.scratch_bytes} bytes"
                )
            if reason is not None:
                _log.error("data-preparation run %s %s", self.run_id, reason)
                self._terminate_for(reason)
                if not self.completed.wait(_TIMEOUT_KILL_GRACE_S):
                    self.kill()
                return

    def _terminate_for(self, reason: str) -> None:
        # A pair of narrow legacy tests construct ``WorkerHandle`` through
        # ``__new__`` to isolate timeout escalation. Keep that harness valid;
        # production handles always have the lock from ``__init__``.
        lock = getattr(self, "_resource_lock", None)
        if lock is None:
            self._termination_reason = reason
        else:
            with lock:
                if self._termination_reason is None:
                    self._termination_reason = reason
        self.terminate()

    def _heartbeat_silence_s(self) -> float | None:
        """Seconds since this worker last showed a sign of life, or ``None``.

        Falls back to the spawn time until the first beat lands, because the
        failure this exists to catch wedges the worker before it ever beats.
        """
        # getattr, for the same reason ``_terminate_for`` uses it: a pair of
        # legacy tests build handles through ``__new__`` and never run __init__.
        since: datetime | None = getattr(self, "last_heartbeat_at", None) or getattr(
            self, "_started_at", None
        )
        if since is None:
            return None
        return max(0.0, (datetime.now(UTC) - since).total_seconds())

    def resource_snapshot(self) -> dict[str, Any]:
        """Operator-safe current resource/liveness state (no host paths)."""
        with self._resource_lock:
            sample = self._resource_sample
            reason = self._termination_reason
        heartbeat_age = None
        if self.last_heartbeat_at is not None:
            heartbeat_age = max(
                0.0, (datetime.now(UTC) - self.last_heartbeat_at).total_seconds()
            )
        return {
            "run_id": str(self.run_id),
            "project_id": str(self.project_id) if self.project_id is not None else None,
            "pid": self.pid,
            "rss_bytes": sample.rss_bytes,
            "scratch_bytes": sample.scratch_bytes,
            "heartbeat_age_s": heartbeat_age,
            "termination_reason": reason,
        }

    def _disarm_timeout(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _pump_output(self) -> None:
        """Drain the worker's stdout/stderr into the bounded log.

        DRAINING is the contract; persisting is best effort. If this thread ever
        stopped reading, the OS pipe would fill and the worker would block on
        write — turning a logging problem into a hung apply. So a write failure
        is logged once and the loop keeps consuming (and discarding) rather than
        exiting.
        """
        stream = self._proc.stdout
        assert stream is not None
        failed = False
        try:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                if failed or self._log_writer is None:
                    continue  # keep draining so the worker never blocks
                try:
                    self._log_writer.write(chunk)
                except Exception:  # noqa: BLE001
                    failed = True
                    _log.exception(
                        "diagnostics log write failed for run %s; "
                        "continuing to drain the worker pipe",
                        self.run_id,
                    )
        except Exception:  # noqa: BLE001
            _log.exception("diagnostics log pump failed for run %s", self.run_id)
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    def terminate(self) -> None:
        """Request cooperative cancel: SIGTERM the worker's process group, whose
        handler flips the cancel flag the orchestrator polls between tasks. Signals
        the group (not just the worker) so any native child is included."""
        self._signal_group(signal.SIGTERM)

    def kill(self) -> None:
        """Force-kill the worker's whole process group (worker + any native child)."""
        self._signal_group(signal.SIGKILL)

    def _signal_group(self, sig: int) -> None:
        if self._proc.poll() is not None:
            return  # already exited
        try:
            # The worker is its own session/group leader (spawn_worker uses
            # start_new_session), so its PGID == its PID; signalling the group reaps
            # native (GDAL) children too.
            os.killpg(os.getpgid(self._proc.pid), sig)
        except (ProcessLookupError, PermissionError):
            pass  # raced with exit / not signallable — nothing to do

    @property
    def pid(self) -> int:
        return self._proc.pid

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the run reaches a terminal state. Returns ``True`` if so."""
        return self.completed.wait(timeout=timeout)

    def _run(self) -> None:
        try:
            with os.fdopen(self._read_fd, "r") as stream:
                for event in read_events(stream):
                    if isinstance(event, Heartbeat):
                        # Recorded here rather than in apply_event: liveness
                        # is a property of this process's handle, not durable
                        # state to replay onto the control plane.
                        self.last_heartbeat_at = event.ts
                        continue
                    # A budget breach is parent-authoritative. SIGTERM asks the
                    # worker to unwind cleanly, and that unwind may emit an
                    # ordinary cancelled/failed RunComplete. Do not let it erase
                    # the measured resource reason; EOF takes the crash-finalizer
                    # path and records the run failed with that exact evidence.
                    if isinstance(event, RunComplete):
                        with self._resource_lock:
                            terminated_for_budget = self._termination_reason is not None
                        if terminated_for_budget:
                            continue
                    status = apply_event(event, backend=self._backend, bus=self._bus)
                    if status is not None:
                        self.terminal_status = status
        except Exception:
            _log.exception(
                "data-preparation worker reader for run %s failed", self.run_id
            )
        finally:
            self._finish()

    def _close_liveness(self) -> None:
        """Release the parent's hold on the liveness pipe. Idempotent."""
        if self._liveness_write_fd is not None:
            try:
                os.close(self._liveness_write_fd)
            except OSError:
                pass
            self._liveness_write_fd = None

    def _finish(self) -> None:
        # First, so a run that finishes just before its ceiling cannot be
        # signalled after the fact.
        self._disarm_timeout()
        self._resource_stop.set()
        try:
            rc: int | None = self._proc.wait(timeout=30)
        except Exception:  # noqa: BLE001
            # EOF on the IPC pipe but the process is still there: the same wedge
            # ``_on_timeout`` handles, one step later. Reaping is what releases
            # the project's ownership lease, so leaving it alive holds the
            # project until the API restarts.
            _log.error(
                "data-preparation run %s did not exit after its IPC pipe closed; "
                "killing its process group",
                self.run_id,
            )
            self.kill()
            try:
                rc = self._proc.wait(timeout=30)
            except Exception:  # noqa: BLE001
                _log.critical(
                    "data-preparation run %s could not be reaped after SIGKILL",
                    self.run_id,
                    exc_info=True,
                )
                rc = None
        # Join the pump AFTER the process is reaped, so the tail of a crash —
        # the faulthandler stack dump — is not lost to a race with teardown.
        if self._pump is not None:
            self._pump.join(timeout=10)
        if self._log_writer is not None:
            self._log_writer.close()
        # The worker has exited (its IPC pipe hit EOF); drop our liveness write end
        # so the fd doesn't leak across the API process's many applies.
        self._close_liveness()
        if self.terminal_status is None:
            self._finalize_failed(rc)
        self.completed.set()
        if self._on_done is not None:
            try:
                self._on_done(self)
            except Exception:  # noqa: BLE001
                _log.exception(
                    "data-preparation worker on_done hook failed for run %s",
                    self.run_id,
                )

    def _finalize_failed(self, rc: int | None) -> None:
        """The worker died without reporting a terminal run state — mark the run
        and any non-terminal tasks failed so polling/SSE see a terminal state."""
        err = self._termination_reason or (
            f"data-preparation worker exited (code={rc}) without a terminal run state"
        )
        now = datetime.now(UTC)
        # Fail the worker's in-flight tasks (worker-specific); the shared run-end
        # trio (complete_run → publish → clear cancellation) is delegated below.
        try:
            for task in self._backend.task.list_for_run(self.run_id):
                if task.status in _NON_TERMINAL_TASK:
                    self._backend.task.complete_task(
                        task.id, status="failed", completed_at=now, error=err
                    )
        except Exception:
            _log.exception(
                "failed to fail in-flight tasks for crashed worker run %s",
                self.run_id,
            )
        finalize_run(
            run_repo=self._backend.run,
            bus=self._bus,
            run_id=self.run_id,
            status="failed",
            error=err,
        )
        self.terminal_status = "failed"


# 10 MiB x 5 files = 50 MiB retained per run. "Retained", NOT "max produced":
# a worker may emit far more; the oldest slice is dropped as it does.
_LOG_MAX_BYTES = 10 * 1024 * 1024
_LOG_BACKUPS = 4


def _resolve_diagnostics_dir(job: WorkerJob) -> tuple[Path, bool]:
    """Pick where this run's worker log lives. Returns ``(dir, durable)``.

    Preferred: ``artifacts/<project_id>/runs/<run_id>/diagnostics/``, which
    survives scratch cleanup — the point of moving off ``scratch`` is that a
    failed run's evidence used to be deleted by routine maintenance.

    Fallback: the scratch path, when the artifacts root is unset or unwritable.
    That fallback is **explicitly degraded**: scratch can be cleared by
    ``clear_scratch`` or a project reset, so the log is NOT durable. The caller
    records which one it got, so nobody later assumes a guarantee that was never
    made.

    A run must never fail because its log could not be placed.
    """
    if job.artifact_dir:
        candidate = Path(job.artifact_dir) / "runs" / str(job.run_id) / "diagnostics"
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            # 0o700: the log carries redacted-but-operational detail and native
            # stack dumps; it is for the service user, not the world.
            candidate.chmod(0o700)
            return candidate, True
        except OSError:
            _log.warning(
                "diagnostics artifacts dir unusable for run %s; falling back to "
                "scratch (NOT durable)",
                job.run_id,
                extra={"event": "diagnostics.fallback", "run_id": str(job.run_id)},
            )
    scratch = Path(job.scratch_dir)
    scratch.mkdir(parents=True, exist_ok=True)
    return scratch, False


def _relative_uri(job: WorkerJob, log_dir: Path, *, durable: bool) -> str:
    """A ``data_dir``-relative DIRECTORY reference for the incident record.

    A directory, not a filename, because the log rotates — ``worker.log`` becomes
    ``worker.log.1`` and a stored filename would silently stop resolving.
    Relative, because an absolute host path in an unauthenticated API response
    discloses the deployment's layout.
    """
    suffix = "" if durable else " (scratch fallback; not durable)"
    if not job.data_dir:
        # No storage root supplied (tests, and any caller predating the field):
        # fall back to the bare directory name rather than an absolute path.
        return log_dir.name + suffix
    try:
        return str(log_dir.relative_to(Path(job.data_dir))) + suffix
    except ValueError:
        # Outside data_dir — a scratch root elsewhere on disk. Still must not
        # disclose the absolute layout.
        return log_dir.name + suffix


def _reap_unstarted(
    proc: subprocess.Popen[bytes],
    read_fd: int,
    liveness_write_fd: int,
    writer: BoundedRotatingWriter,
) -> None:
    """Release everything a spawn allocated when the handoff failed.

    Every step is independently best-effort: this runs while an exception is
    propagating, and a cleanup failure must never replace the spawn failure the
    caller is about to see.
    """
    for close in (
        lambda: os.close(read_fd),
        lambda: os.close(liveness_write_fd),
        writer.close,
        proc.kill,
        lambda: proc.wait(timeout=5),
        lambda: proc.stdout.close() if proc.stdout is not None else None,
    ):
        try:
            close()
        except Exception:  # noqa: BLE001 - cleanup on an already-failing path
            _log.debug("worker spawn cleanup step failed", exc_info=True)


def spawn_worker(
    job: WorkerJob,
    *,
    backend: OrchestrationProgressBackend,
    bus: Any | None,
    on_done: Callable[[WorkerHandle], None] | None = None,
    timeout_s: float | None = None,
    resource_budget: WorkerResourceBudget | None = None,
    inherit_fds: tuple[int, ...] = (),
    _argv: list[str] | None = None,
) -> WorkerHandle:
    """Launch ``python -m ghsci.orchestration.worker`` for ``job`` and start its
    reader thread. The worker writes IPC events to an inherited pipe (fd number
    passed via ``GHSCI_WORKER_IPC_FD``); its stdout/stderr (native-stack noise +
    logs) go to ``<scratch_dir>/worker-<run_id>.log`` for debugging.

    The worker runs in its own session/process group (``start_new_session``) and
    holds the read end of a **liveness pipe** (fd via ``GHSCI_PARENT_LIVENESS_FD``)
    whose write end the API keeps open: if the API dies for any reason the kernel
    closes that end, the worker reads EOF and exits, so it can never orphan while
    holding the project-DB lock. ``WorkerHandle`` owns the write end.

    ``inherit_fds`` are extra descriptors handed to the child and then forgotten by
    this process. Today that is the launcher's project-database claim: an ``flock``
    lives on the open file description, so passing the descriptor transfers the
    claim without a moment's gap and lets the kernel drop it when the worker exits.
    Deliberately not announced through the environment — the worker never needs to
    name it, and Python will not close a descriptor it has no object for.

    ``_argv`` overrides the worker command (tests use a fake worker process).
    """
    read_fd, write_fd = os.pipe()
    # Liveness pipe: the API parent holds the WRITE end for this worker's lifetime;
    # the worker watches the READ end and exits the instant it sees EOF (the parent
    # died — kill -9, --reload restart, crash), so an orphan can never keep the
    # project-DB lock. See worker._watch_liveness_and_exit.
    life_r, life_w = os.pipe()
    env = dict(os.environ)
    env["GHSCI_WORKER_IPC_FD"] = str(write_fd)
    env["GHSCI_PARENT_LIVENESS_FD"] = str(life_r)
    # Dump a native (C) stack on a fatal signal (e.g. a DuckDB FATAL escalating
    # to SIGABRT) into the worker log, so crashes that bypass Python exception
    # handling are still diagnosable.
    env["PYTHONFAULTHANDLER"] = "1"
    argv = _argv or [sys.executable, "-m", "ghsci.orchestration.worker"]

    # The PARENT picks the diagnostics path, not the worker: only this side knows
    # whether the durable artifacts location was writable or whether we fell back
    # to scratch, and the incident record must name the file that actually exists.
    # The chosen URI is handed to the worker on the job so its envelopes can carry
    # it (see WorkerJob.diagnostics_log_uri).
    log_dir, durable = _resolve_diagnostics_dir(job)
    log_path = log_dir / "worker.log"
    job = job.model_copy(
        update={"diagnostics_log_uri": _relative_uri(job, log_dir, durable=durable)}
    )
    # stdout/stderr are drained by a PUMP rather than handed to the file directly,
    # so the retention ceiling is enforced while the worker runs. Handing over an
    # fd cannot bound anything: a runaway worker fills the disk before it exits,
    # and this disk also holds every project database.
    writer = BoundedRotatingWriter(
        log_path, max_bytes=_LOG_MAX_BYTES, backups=_LOG_BACKUPS
    )
    spawned = False
    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            # Inherit the IPC write end + the liveness READ end. NOT life_w: if the
            # child held a write end, EOF would never fire when the API alone dies.
            pass_fds=(write_fd, life_r, *inherit_fds),
            # Own session/process group: insulates the worker from terminal/`make`
            # signals and lets WorkerHandle reap it (and native children) via killpg.
            start_new_session=True,
            env=env,
        )
        spawned = True
    finally:
        # Parent drops its copies: the IPC write end (so EOF fires when the child
        # exits), the liveness READ end (the parent keeps only the WRITE end), and
        # the log file (the child holds its own dup). On spawn failure, also release
        # the liveness WRITE end so it doesn't leak.
        os.close(write_fd)
        os.close(life_r)
        if not spawned:
            writer.close()
            os.close(life_w)

    assert proc.stdin is not None
    try:
        proc.stdin.write(job.model_dump_json().encode("utf-8"))
        proc.stdin.close()
    except Exception:
        # The child died before reading its job (broken interpreter, import-time
        # crash), so the write hits a closed pipe. ``WorkerHandle`` is what
        # normally owns these — it does not exist yet, so nothing else would
        # ever release them and each failed spawn would leak an fd pair, a log
        # file and an unreaped process.
        _reap_unstarted(proc, read_fd, life_w, writer)
        raise

    handle = WorkerHandle(
        timeout_s=timeout_s,
        resource_budget=resource_budget,
        scratch_root=Path(job.scratch_dir),
        run_id=job.run_id,
        project_id=job.project_id,
        proc=proc,
        read_fd=read_fd,
        backend=backend,
        bus=bus,
        on_done=on_done,
        liveness_write_fd=life_w,
        log_writer=writer,
        diagnostics_log_uri=job.diagnostics_log_uri,
    )
    handle.start()
    return handle


class WorkerSupervisor:
    """Owns the live apply-worker subprocesses, keyed by run id.

    One place spawns / tracks / cancels / reaps workers, replacing the bare
    ``app.state.workers`` dict and the per-route ``_drop_worker`` closures. The
    map is guarded by a lock because it's touched from two contexts: the async
    request handlers (spawn, cancel) and each ``WorkerHandle``'s reader **thread**
    (the ``on_done`` callback, when a run reaches a terminal state). Created once
    per app and owned by the FastAPI lifespan, which calls :meth:`shutdown` on
    stop.

    The ``spawn`` callable is injectable so the map lifecycle is unit-testable
    without launching real subprocesses; production uses :func:`spawn_worker`.
    """

    def __init__(
        self,
        *,
        spawn: Callable[..., WorkerHandle] = spawn_worker,
    ) -> None:
        self._spawn = spawn
        self._workers: dict[RunId, WorkerHandle] = {}
        self._in_process: dict[str, threading.Thread] = {}
        # Run ids whose worker is being launched but does not exist yet. See
        # ``reserve``.
        self._reserved: set[RunId] = set()
        self._accepting = True
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._spawning = 0

    def submit_in_process(
        self,
        execution_id: str,
        target: Callable[[], None],
        *,
        name: str,
    ) -> threading.Thread:
        """Run the test/dev adapter under lifespan ownership.

        Production phases use subprocesses. This adapter is intentionally
        non-daemon and shutdown joins it before SQLite is closed.
        """

        def _run() -> None:
            try:
                target()
            finally:
                with self._lock:
                    if self._in_process.get(execution_id) is thread:
                        del self._in_process[execution_id]

        thread = threading.Thread(target=_run, name=name, daemon=False)
        with self._lock:
            if not self._accepting:
                raise RuntimeError("execution supervisor is shutting down")
            if execution_id in self._in_process:
                raise RuntimeError(f"execution {execution_id} is already active")
            self._in_process[execution_id] = thread
            thread.start()
        return thread

    @contextmanager
    def reserve(self, run_id: RunId) -> Iterator[None]:
        """Hold ``run_id`` as owning the project database across the launch.

        The launcher releases the API's cached project handle before spawning,
        so between that release and the worker's own open the file belongs to
        nobody — and a project-DB read landing there would re-open it read-write
        in the API and cache it, which is exactly what makes the worker's
        exclusive open fail and takes the whole ingest down with it.

        The reservation makes ``is_tracked`` true for that window, so such a
        read is answered ``pipeline_running`` — the answer it gets a moment
        later anyway. Released on exit; a spawn that raises releases it too, and
        the handle registered inside the block carries the run from there.
        """
        with self._lock:
            self._reserved.add(run_id)
        try:
            yield
        finally:
            with self._lock:
                self._reserved.discard(run_id)

    def spawn(
        self,
        job: WorkerJob,
        *,
        backend: OrchestrationProgressBackend,
        bus: Any | None,
        timeout_s: float | None = None,
        resource_budget: WorkerResourceBudget | None = None,
        inherit_fds: tuple[int, ...] = (),
        on_exit: Callable[[WorkerHandle], None] | None = None,
    ) -> WorkerHandle:
        """Spawn + track an apply worker. The handle removes itself from the map
        when its run reaches a terminal state (via the reader thread's
        ``on_done``).

        ``on_exit`` runs after the subprocess has been **reaped**, not when it
        reports its terminal status. The two moments differ by however long the
        worker takes to shut down, and in that window it still holds the
        project database's exclusive writer lock — so anything that opens the
        project database has to wait for this one, not for the status.
        """

        def _done(handle: WorkerHandle) -> None:
            self._forget(handle)
            if on_exit is not None:
                on_exit(handle)

        with self._condition:
            if not self._accepting:
                raise RuntimeError("execution supervisor is shutting down")
            self._spawning += 1

        try:
            spawn_kwargs: dict[str, Any] = {
                "backend": backend,
                "bus": bus,
                "on_done": _done,
                "timeout_s": timeout_s,
                "inherit_fds": inherit_fds,
            }
            # Preserve compatibility with injected test/dev spawners predating
            # budgets; production always supplies the configured value.
            if resource_budget is not None:
                spawn_kwargs["resource_budget"] = resource_budget
            handle = self._spawn(job, **spawn_kwargs)
        except BaseException:
            with self._condition:
                self._spawning -= 1
                self._condition.notify_all()
            raise
        with self._condition:
            # Completion-before-registration guard: ``spawn_worker`` starts the
            # reader thread before returning, so a fast worker can fire
            # ``on_done`` (= ``_forget``) before we reach this line — finding
            # nothing in the map to forget. ``terminal_status`` is set BEFORE
            # ``on_done`` runs (both the normal and crash paths), so a handle
            # that is already terminal must NOT be tracked: registering it would
            # leave it in the map forever (``is_tracked`` stuck True → project-DB
            # readers see ``pipeline_running`` after the subprocess is gone).
            if handle.terminal_status is None:
                self._workers[job.run_id] = handle
            self._spawning -= 1
            self._condition.notify_all()
        return handle

    def _forget(self, handle: WorkerHandle) -> None:
        # Pop by identity: a fast re-spawn of the same run id must not be evicted
        # by the OLD worker's terminal callback (the bare ``workers.pop(rid)`` the
        # routes used had this latent race).
        with self._lock:
            if self._workers.get(handle.run_id) is handle:
                del self._workers[handle.run_id]

    def get(self, run_id: RunId) -> WorkerHandle | None:
        with self._lock:
            return self._workers.get(run_id)

    def live_count(self) -> int:
        """How many apply subprocesses this box is currently carrying.

        Registered + reserved + mid-spawn, because all three already own (or
        are about to own) a worker's memory footprint: counting only the
        registered map would let a burst of concurrent launches all pass an
        admission check before any of them appeared in it.

        Used by the workflow engine's admission check
        (``executor.max_concurrent_applies``), which is why it is a count
        rather than a semaphore — the caller must be able to *decline without
        blocking* and retry on the next sweep.
        """
        with self._lock:
            return len(self._workers) + len(self._reserved) + self._spawning

    def snapshots(self) -> list[dict[str, Any]]:
        """Point-in-time resource snapshots for active registered workers."""
        with self._lock:
            handles = list(self._workers.values())
        return [handle.resource_snapshot() for handle in handles]

    def is_tracked(self, run_id: RunId) -> bool:
        """Whether a live worker for ``run_id`` owns the project DB read-write —
        either registered, or reserved because it is mid-launch (see
        :meth:`reserve`). ``project_db_locked`` uses this to decide whether a
        project-DB read must wait for an in-flight ingest."""
        with self._lock:
            return run_id in self._workers or run_id in self._reserved

    def cancel(self, run_id: RunId) -> bool:
        """Cooperatively cancel a tracked worker (SIGTERM its process group, which
        flips the cancel flag its orchestrator polls). Returns ``True`` if a live
        worker was signalled, ``False`` if none is tracked (already finished, or an
        in-process run)."""
        handle = self.get(run_id)
        if handle is None:
            return False
        handle.terminate()
        return True

    def shutdown(self, *, grace_seconds: float = 0.5) -> None:
        """Terminate — then kill — every live worker (FastAPI lifespan stop).
        Best-effort: a worker also self-exits when the API dies via its liveness
        pipe, so this is the graceful fast path; the watchdog covers crashes."""
        with self._condition:
            self._accepting = False
            self._condition.notify_all()
            while self._spawning:
                self._condition.wait()
            handles = list(self._workers.values())
            in_process = list(self._in_process.values())
        for handle in handles:
            try:
                handle.terminate()
            except Exception:  # noqa: BLE001 - best-effort shutdown
                pass
        deadline = time.monotonic() + grace_seconds
        for handle in handles:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                handle.wait(timeout=remaining)
            except Exception:  # noqa: BLE001 - shutdown continues to force-kill
                pass
        for handle in handles:
            if not handle.completed.is_set():
                try:
                    handle.kill()
                except Exception:  # noqa: BLE001 - best-effort shutdown
                    pass
        # Reaping is not optional: reader callbacks use control-plane storage.
        # One shared deadline bounds total shutdown time rather than granting
        # every wedged worker another 30 seconds serially.
        reap_deadline = time.monotonic() + _SHUTDOWN_REAP_TIMEOUT_S
        unreaped: list[str] = []
        for handle in handles:
            remaining = max(0.0, reap_deadline - time.monotonic())
            if not handle.wait(timeout=remaining):
                unreaped.append(str(handle.run_id))
        # In-process execution cannot be killed safely. It is test/dev only and
        # must finish before the control plane is closed, but shutdown itself
        # still has a hard ceiling.
        thread_deadline = time.monotonic() + _IN_PROCESS_SHUTDOWN_TIMEOUT_S
        for thread in in_process:
            thread.join(timeout=max(0.0, thread_deadline - time.monotonic()))
        live_threads = [thread.name for thread in in_process if thread.is_alive()]
        if unreaped or live_threads:
            raise RuntimeError(
                "execution supervisor could not quiesce before storage shutdown: "
                f"unreaped_workers={unreaped}, live_in_process={live_threads}"
            )


__all__ = ["WorkerHandle", "WorkerSupervisor", "apply_event", "spawn_worker"]
