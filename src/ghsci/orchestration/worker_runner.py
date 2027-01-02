"""API-side consumption of apply-worker IPC events.

The apply worker (``worker.py``) runs the pipeline in a separate process and
reports progress as ``worker_ipc`` events over fd 3. This module turns each event
back into the global-DB write the API process must perform (it is the sole writer
of the global DB), so progress polled from the stored rows reads exactly as it did
when the orchestrator ran in-process.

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
from typing import Any, Literal

from ghsci.diagnostics_log import BoundedRotatingWriter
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
    TaskDownloadProgress,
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

# How long a stopped worker (cancelled, or past a ceiling) gets to honour SIGTERM
# before SIGKILL — Kubernetes' default termination grace. Generous enough for a
# cooperative shutdown to finish the block it is on and write its outcomes;
# anything longer just extends how long the project stays locked by a process
# that has been asked to go.
_STOP_GRACE_S = 30.0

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
    """Apply one worker event to the real global ``backend``. ``bus`` holds the
    cancellation flags the run's finalization clears (may be ``None`` in tests).

    Returns the terminal ``RunStatus`` when the event is a ``RunComplete``
    (so the caller knows a clean terminal was reached), else ``None``.
    """

    if isinstance(event, TasksPlanned):
        backend.task.bulk_insert_tasks(event.tasks)
        return None
    if isinstance(event, RunRunning):
        backend.run.mark_run_running(event.run_id, started_at=event.started_at)
        return None
    if isinstance(event, TaskReady):
        backend.task.transition_ready([event.task_id])
        return None
    if isinstance(event, TaskRunning):
        backend.task.mark_task_running(event.task_id, started_at=event.started_at)
        return None
    if isinstance(event, TaskComplete):
        # Two branches, one difference: whether the event carried a failure. The
        # incident and the terminal state must land in ONE transaction, so the
        # port owns the pair rather than the caller composing them — a crash
        # between two separate writes is exactly the partial state the combined
        # event exists to prevent.
        #
        # Durably idempotent, not a no-op: the incident insert deduplicates on
        # its worker-minted id, but a replayed event still re-completes the task.
        if event.failure is not None:
            backend.complete_task_with_incident(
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
            backend.task.complete_task(
                event.task_id,
                status=event.status,
                completed_at=event.completed_at,
                ingestion_run_id=event.ingestion_run_id,
                indicator_result_set_id=event.indicator_result_set_id,
                report_run_id=event.report_run_id,
                error=event.error,
                performance_json=event.performance_json,
            )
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
            # A run-scoped incident is written before the terminal state: if that
            # write fails, the run must still end ``failed`` rather than stay
            # running until startup reconciliation.
            retry_as_failed=event.failure is not None,
        )
    if isinstance(event, TaskDownloadProgress):
        # Only the workflow backend keeps a live byte count; any other backend
        # has nowhere to put one, and it is display-only.
        record = getattr(backend, "record_download_progress", None)
        if record is not None:
            try:
                record(event.task_id, event.bytes_done, event.bytes_total)
            except Exception:  # noqa: BLE001 - display only, as _download_reporter
                _log.debug(
                    "download progress for %s not recorded",
                    event.task_id,
                    exc_info=True,
                )
        return None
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


class ExecutionStoppingError(RuntimeError):
    """Nothing new starts: the API is stopping. The next start takes the phase up."""


class WorkerHandle:
    """Owns one data-preparation worker subprocess and its fd-3 reader thread.

    The reader thread applies each event to the real global ``backend`` via
    :func:`apply_event`. When the worker's pipe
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
        principal_id: str | None = None,
    ) -> None:
        self.run_id = run_id
        self._principal_id = principal_id
        # Wall-clock ceiling. Without one, a loader wedged on a socket with
        # no read deadline hangs its run forever and only an API restart
        # recovers it — the run stays 'running' and nothing surfaces why.
        self._timeout_s = timeout_s
        self._started_monotonic = time.monotonic()
        # Set by the first ``stop``: when the monitor SIGKILLs, and whether the
        # stop was a user cancel (no ``_termination_reason``).
        self._kill_at: float | None = None
        self._stop_requested = False
        # Set by ``abandon``: the API is stopping, and its cut is not a verdict.
        self._abandoned = False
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
        # Unconditional: the monitor is the one enforcer — wall-clock ceiling,
        # heartbeat liveness, resource budgets, and the kill once a stop's grace
        # runs out — and a deployment that budgets nothing still needs a wedged
        # worker noticed.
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

    def stop(self, reason: str | None = None) -> None:
        """Stop this worker: SIGTERM now, and the monitor SIGKILLs its process
        group if it is still alive ``_STOP_GRACE_S`` later.

        The one way a running worker is ended: a user cancel (``reason=None``)
        or a breached ceiling, whose ``reason`` becomes the run's failure.
        SIGTERM alone is not enough — the worker's handler only flips the cancel
        flag its code polls, so a worker inside a download, a lock wait or
        native code never sees it. Never blocks, so the API's cancel returns at
        once; idempotent: the first call fixes the deadline and the reason.
        """
        with self._resource_lock:
            if self._kill_at is None:
                self._kill_at = time.monotonic() + _STOP_GRACE_S
                self._termination_reason = reason
                self._stop_requested = True
        self.terminate()

    def abandon(self) -> None:
        """Stop this worker because the API is stopping.

        What the stop cuts is not recorded, so the phase stays ``running`` as after
        an API crash, and the next start takes it up again
        (``WorkflowReconciler.on_startup``). A run already being stopped, by its
        user or by a ceiling, keeps that ending.
        """
        with self._resource_lock:
            self._abandoned = self._kill_at is None
        self.terminate()

    def _monitor_resources(self) -> None:
        """Watch the worker until it exits: stop it when it breaches a ceiling,
        and kill it once a stop's grace has run out. The only place a running
        worker is killed."""
        while not self._resource_stop.wait(self._resource_budget.poll_interval_s):
            # Until the process exits, not until it reports: a worker that sent
            # its result and then hung still holds the project.
            if self._proc.poll() is not None:
                return
            if self._kill_at is not None:
                if time.monotonic() >= self._kill_at:
                    _log.error(
                        "data-preparation run %s ignored SIGTERM for %ss; killing "
                        "its process group",
                        self.run_id,
                        _STOP_GRACE_S,
                    )
                    self.kill()
                    return
                continue
            reason = self._breached_limit()
            if reason is not None:
                _log.error("data-preparation run %s %s", self.run_id, reason)
                self.stop(reason)

    def _breached_limit(self) -> str | None:
        """The first ceiling the worker is past, or ``None``. Records the
        resource sample ``resource_snapshot`` reports."""
        elapsed = time.monotonic() - self._started_monotonic
        if self._timeout_s and elapsed > self._timeout_s:
            return f"worker wall-clock budget exceeded: limit={self._timeout_s}s"
        silent_for = self._heartbeat_silence_s()
        if silent_for is not None and silent_for > _HEARTBEAT_STALE_S:
            return (
                "worker stopped reporting liveness: no heartbeat for "
                f"{silent_for:.0f}s (limit={_HEARTBEAT_STALE_S}s)"
            )
        budget = self._resource_budget
        raw = sample_worker(
            self.pid, self._scratch_root or Path("/__ghsci_no_scratch__")
        )
        sample = WorkerResourceSample(
            rss_bytes=raw.rss_bytes,
            scratch_bytes=max(0, raw.scratch_bytes - self._scratch_baseline),
        )
        with self._resource_lock:
            self._resource_sample = sample
        if budget.memory_bytes and sample.rss_bytes > budget.memory_bytes:
            return (
                "worker memory budget exceeded: "
                f"rss={sample.rss_bytes} limit={budget.memory_bytes} bytes"
            )
        if budget.scratch_bytes and sample.scratch_bytes > budget.scratch_bytes:
            return (
                "worker scratch budget exceeded: "
                f"allocated={sample.scratch_bytes} limit={budget.scratch_bytes} bytes"
            )
        return None

    def _heartbeat_silence_s(self) -> float | None:
        """Seconds since this worker last showed a sign of life, or ``None``.

        Falls back to the spawn time until the first beat lands, because the
        failure this exists to catch wedges the worker before it ever beats.
        """
        # getattr: a legacy test builds handles through ``__new__`` and never
        # runs __init__.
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
        from ghsci.principal import acting_as

        with acting_as(self._principal_id):
            self._read_until_eof()

    def _read_until_eof(self) -> None:
        cancellation: RunComplete | None = None
        try:
            with os.fdopen(self._read_fd, "r") as stream:
                for event in read_events(stream):
                    if isinstance(event, Heartbeat):
                        # Recorded here rather than in apply_event: liveness
                        # is a property of this process's handle, not durable
                        # state to replay onto the control plane.
                        self.last_heartbeat_at = event.ts
                        continue
                    if (
                        self._abandoned
                        and isinstance(event, TaskComplete | RunComplete)
                        and event.status != "succeeded"
                    ):
                        # The unwind reports what the stop cut as cancelled. What
                        # succeeded first is kept: the next start does not redo it.
                        continue
                    # A breached ceiling is parent-authoritative. SIGTERM asks the
                    # worker to unwind cleanly, and that unwind may emit an
                    # ordinary cancelled/failed RunComplete. Do not let it erase
                    # the measured reason; EOF takes ``_finalize_unreported`` and
                    # records the run failed with that exact evidence.
                    if isinstance(event, RunComplete):
                        with self._resource_lock:
                            breached = self._termination_reason is not None
                        if breached:
                            continue
                        if event.status == "cancelled":
                            # A cancelled workflow can be retried immediately. The
                            # child still owns the DuckDB handoff until process exit.
                            cancellation = event
                            continue
                    status = apply_event(event, backend=self._backend, bus=self._bus)
                    if status is not None:
                        self.terminal_status = status
        except Exception:
            _log.exception(
                "data-preparation worker reader for run %s failed", self.run_id
            )
        finally:
            self._finish(cancellation)

    def _close_liveness(self) -> None:
        """Release the parent's hold on the liveness pipe. Idempotent."""
        if self._liveness_write_fd is not None:
            try:
                os.close(self._liveness_write_fd)
            except OSError:
                pass
            self._liveness_write_fd = None

    def _finish(self, cancellation: RunComplete | None = None) -> None:
        # First, so a run that finishes just before its ceiling cannot be
        # signalled after the fact.
        self._resource_stop.set()
        try:
            rc: int | None = self._proc.wait(timeout=30)
        except Exception:  # noqa: BLE001
            # EOF on the IPC pipe but the process is still there: the same wedge
            # ``stop``'s grace handles, one step later. Reaping is what releases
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
        if self.terminal_status is None and not self._abandoned:
            if (
                cancellation is not None
                and rc is not None
                and self._termination_reason is None
            ):
                try:
                    self.terminal_status = apply_event(
                        cancellation, backend=self._backend, bus=self._bus
                    )
                except Exception:
                    _log.exception(
                        "Could not record cancellation for run %s", self.run_id
                    )
            if self.terminal_status is None:
                self._finalize_unreported(rc)
        self.completed.set()
        if self._on_done is not None:
            try:
                self._on_done(self)
            except Exception:  # noqa: BLE001
                _log.exception(
                    "data-preparation worker on_done hook failed for run %s",
                    self.run_id,
                )

    def _finalize_unreported(self, rc: int | None) -> None:
        """The worker exited without reporting a terminal run state. Settle the
        run and its unfinished tasks so polling sees one: ``cancelled`` for a
        user cancel that had to be killed (what the cooperative path records),
        else ``failed`` with the breached ceiling or the exit code."""
        cancelled = self._stop_requested and self._termination_reason is None
        status: Literal["cancelled", "failed"] = "cancelled" if cancelled else "failed"
        err = None
        if not cancelled:
            err = self._termination_reason or (
                f"data-preparation worker exited (code={rc}) without a terminal "
                "run state"
            )
        now = datetime.now(UTC)
        # Settle the worker's unfinished tasks; the shared run-end pair
        # (complete_run → clear cancellation) is delegated below. The verdicts are
        # the ones a stopped phase gives its tasks (``complete_phase``): what was
        # running did not finish, and carries the reason the worker stopped, which
        # only this path knows; what never started did not run. A step that never
        # started used to be failed with it, and a crash then listed every later
        # step as a failed one, burying the step that was cut.
        unstarted: Literal["cancelled", "skipped"] = (
            "cancelled" if cancelled else "skipped"
        )
        try:
            for task in self._backend.task.list_for_run(self.run_id):
                if task.status in _NON_TERMINAL_TASK:
                    self._backend.task.complete_task(
                        task.id,
                        status=status if task.status == "running" else unstarted,
                        completed_at=now,
                        error=err,
                    )
        except Exception:
            _log.exception(
                "failed to settle in-flight tasks for worker run %s", self.run_id
            )
        finalize_run(
            run_repo=self._backend.run,
            bus=self._bus,
            run_id=self.run_id,
            status=status,
            error=err,
        )
        self.terminal_status = status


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
    # The worker gets runtime credentials only, even when the parent still
    # uses compatibility bootstrap. Do this before allocating process resources.
    from ghsci.principal import current_principal
    from ghsci.settings.deployment import AuthSettings, DeploymentConfig, MailSettings

    deployment = DeploymentConfig.model_validate_json(job.deployment_json)
    # Workers execute geospatial computations, never HTTP auth, outbound mail,
    # or API-only GTFS link-key / Mobility Database refresh-token operations.
    # Strip API-only sections/secrets before re-serializing into the child job.
    deployment = deployment.model_copy(
        update={
            "auth": AuthSettings(),
            "mail": MailSettings(),
            "gtfs": deployment.gtfs.model_copy(
                update={
                    "mobilitydatabase_refresh_token": None,
                    "link_secret_keys": None,
                }
            ),
        }
    )
    storage = deployment.storage
    if storage.backend != "duckdb" and storage.runtime_role == "maintenance":
        raise ValueError("Computation workers cannot use the maintenance role")
    if storage.backend != "duckdb":
        storage = storage.model_copy(
            update={
                "dsn": storage.app_dsn or storage.dsn,
                "runtime_role": "application"
                if storage.app_dsn is not None
                else storage.runtime_role,
                "app_dsn": None,
                "maintenance_dsn": None,
                "migrate_on_start": False,
            }
        )
        deployment = deployment.model_copy(update={"storage": storage})
    else:
        # These fields are inert for embedded storage, but stale environment
        # configuration must not smuggle server credentials into its workers.
        deployment = deployment.model_copy(
            update={
                "storage": storage.model_copy(
                    update={
                        "dsn": None,
                        "app_dsn": None,
                        "maintenance_dsn": None,
                        "runtime_role": "owner",
                    }
                )
            }
        )
    job = job.model_copy(
        update={
            "principal_id": job.principal_id or current_principal(),
            "deployment_json": deployment.model_dump_json(
                context={"reveal_secrets": True}
            ),
        }
    )
    read_fd, write_fd = os.pipe()
    # Liveness pipe: the API parent holds the WRITE end for this worker's lifetime;
    # the worker watches the READ end and exits the instant it sees EOF (the parent
    # died — kill -9, --reload restart, crash), so an orphan can never keep the
    # project-DB lock. See worker._watch_liveness_and_exit.
    life_r, life_w = os.pipe()
    _SCRUBBED_ENV_PREFIXES = ("GHSCI_STORAGE", "GHSCI_AUTH", "GHSCI_MAIL")
    _SCRUBBED_ENV_KEYS = frozenset(
        {
            "GHSCI_MIGRATION_DSN",
            "GHSCI_GTFS",
            "GHSCI_GTFS__LINK_SECRET_KEYS",
            "GHSCI_GTFS__MOBILITYDATABASE_REFRESH_TOKEN",
        }
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(_SCRUBBED_ENV_PREFIXES)
        and key.upper() not in _SCRUBBED_ENV_KEYS
    }
    # Not a credential, and loaders read it from their own environment
    # (``_grdi.directory``): without it a worker looks in the default folder.
    env["GHSCI_STORAGE__REFERENCE_DIR"] = str(storage.reference_dir)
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
        # The run's own directory (``Orchestrator.prepare`` makes it): the
        # parent is shared, so it would count every other run's files.
        scratch_root=Path(job.scratch_dir) / str(job.run_id),
        run_id=job.run_id,
        project_id=job.project_id,
        principal_id=job.principal_id,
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
        self._reserved: dict[RunId, str | None] = {}
        # Run ids cancelled before their worker registered. See ``cancel``.
        self._cancelled: set[RunId] = set()
        self._accepting = True
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._spawning = 0
        # Workers reaped whose ``on_exit`` (publish, then start the next phase)
        # is still running, by project id. See ``in_flight``.
        self._finishing: list[str | None] = []

    def submit_in_process(
        self,
        execution_id: str,
        target: Callable[[], None],
        *,
        name: str,
    ) -> threading.Thread:
        """Run a phase in this process under lifespan ownership.

        Production runs the report phase here; tests run every phase here.
        Intentionally non-daemon: shutdown joins it before SQLite is closed.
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
                raise ExecutionStoppingError("execution supervisor is shutting down")
            if execution_id in self._in_process:
                raise RuntimeError(f"execution {execution_id} is already active")
            self._in_process[execution_id] = thread
            thread.start()
        return thread

    @contextmanager
    def reserve(self, run_id: RunId, project_id: str | None = None) -> Iterator[None]:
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
            self._reserved[run_id] = project_id
        try:
            yield
        finally:
            with self._lock:
                self._reserved.pop(run_id, None)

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
            # Counted as finishing BEFORE it is forgotten, so ``in_flight`` never
            # reads zero between the worker's exit and the next phase's launch.
            project_id = str(job.project_id)
            with self._lock:
                self._finishing.append(project_id)
            try:
                self._forget(handle)
                if on_exit is not None:
                    on_exit(handle)
            finally:
                with self._lock:
                    self._finishing.remove(project_id)

        with self._condition:
            if not self._accepting:
                raise ExecutionStoppingError("execution supervisor is shutting down")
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
            cancelled = job.run_id in self._cancelled
            self._spawning -= 1
            self._condition.notify_all()
        if cancelled:
            handle.stop()
        return handle

    def _forget(self, handle: WorkerHandle) -> None:
        # Pop by identity: a fast re-spawn of the same run id must not be evicted
        # by the OLD worker's terminal callback (the bare ``workers.pop(rid)`` the
        # routes used had this latent race).
        with self._lock:
            if self._workers.get(handle.run_id) is handle:
                del self._workers[handle.run_id]
                self._cancelled.discard(handle.run_id)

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

    def live_project_ids(self) -> frozenset[str]:
        """The projects an apply subprocess is working for: registered,
        reserved (which covers mid-spawn: the launcher spawns inside its
        reservation), or reaped with its ``on_exit`` still starting the next
        phase. Without the last, another project of the same owner could be
        admitted between two phases of this one."""
        with self._lock:
            ids = [
                *(
                    str(handle.project_id)
                    for handle in self._workers.values()
                    if handle.project_id is not None
                ),
                *self._reserved.values(),
                *self._finishing,
            ]
        return frozenset(pid for pid in ids if pid is not None)

    def in_flight(self) -> int:
        """Executions a restart would cut short: apply workers (registered,
        reserved, mid-spawn, or reaped with their ``on_exit`` still publishing)
        and in-process phases (the report).

        What the deploy drain waits on (``GET /system/admission``). Not
        ``live_count``: that one is the worker-slot budget, and the report
        phase spends no slot. Missing it, a deploy stopped the API one second
        into a report and SIGKILLed it 30 s later.
        """
        with self._lock:
            return (
                len(self._workers)
                + len(self._reserved)
                + self._spawning
                + len(self._finishing)
                + len(self._in_process)
            )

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
        """Stop a run's worker: SIGTERM now, SIGKILL after the grace (see
        :meth:`WorkerHandle.stop`). A cancel that lands while the worker is still
        being launched is kept and applied the moment it registers — dropping it
        let the run execute in full. Returns ``True`` if a live worker was
        signalled, ``False`` if none is tracked (finished, launching, or an
        in-process run)."""
        with self._lock:
            self._cancelled.add(run_id)
            handle = self._workers.get(run_id)
        if handle is None:
            return False
        handle.stop()
        return True

    def shutdown(self, *, grace_seconds: float = 0.5) -> None:
        """Terminate — then kill — every live worker (FastAPI lifespan stop). Their
        phases stay ``running`` for the next start (:meth:`WorkerHandle.abandon`).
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
                handle.abandon()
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
        # In-process execution (the report phase) cannot be killed safely. It
        # must finish before the control plane is closed, but shutdown itself
        # still has a hard ceiling. The deploy drain waits for it first
        # (``in_flight``), so a deploy does not end here.
        thread_deadline = time.monotonic() + _IN_PROCESS_SHUTDOWN_TIMEOUT_S
        for thread in in_process:
            thread.join(timeout=max(0.0, thread_deadline - time.monotonic()))
        live_threads = [thread.name for thread in in_process if thread.is_alive()]
        if unreaped or live_threads:
            raise RuntimeError(
                "execution supervisor could not quiesce before storage shutdown: "
                f"unreaped_workers={unreaped}, live_in_process={live_threads}"
            )


__all__ = [
    "ExecutionStoppingError",
    "WorkerHandle",
    "WorkerSupervisor",
    "apply_event",
    "spawn_worker",
]
