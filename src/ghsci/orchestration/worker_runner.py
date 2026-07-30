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
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci.orchestration.events import publish_run_status, publish_task_transition
from ghsci.orchestration.run_finalize import finalize_run
from ghsci.orchestration.worker_ipc import (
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
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.run import RunStatus

_log = logging.getLogger("ghsci.orchestration.worker_runner")

_NON_TERMINAL_TASK = ("pending", "ready", "running")


def apply_event(
    event: WorkerEvent, *, backend: GlobalBackend, bus: Any | None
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
            )
        # SSE publication stays OUTSIDE the durable write in both branches: a
        # failed publish must never roll back a persisted terminal state.
        publish_task_transition(bus, row)
        return None
    if isinstance(event, RunComplete):
        if event.failure is not None:
            backend.complete_run_with_incident(
                event.run_id,
                failure=event.failure,
                status=event.status,
                completed_at=event.completed_at,
                error=event.error or event.failure.technical_summary,
            )
        else:
            backend.run.complete_run(
                event.run_id,
                status=event.status,
                completed_at=event.completed_at,
                error=event.error,
            )
        publish_run_status(bus, event.run_id, event.status)
        if bus is not None:
            bus.clear_cancellation(event.run_id)
        return event.status
    if isinstance(event, LogEvent):
        _log.log(
            logging.WARNING if event.level in ("warning", "error") else logging.INFO,
            "apply worker[pid=%s]: %s",
            event.pid,
            event.message,
        )
        return None
    # Heartbeat (and any future liveness-only event): nothing to apply.
    return None


class WorkerHandle:
    """Owns one apply worker subprocess + the thread draining its fd-3 events.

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
        backend: GlobalBackend,
        bus: Any | None,
        on_done: Callable[[WorkerHandle], None] | None = None,
        liveness_write_fd: int | None = None,
    ) -> None:
        self.run_id = run_id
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
            target=self._run, name=f"apply-worker-{run_id}", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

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
                    status = apply_event(event, backend=self._backend, bus=self._bus)
                    if status is not None:
                        self.terminal_status = status
        except Exception:
            _log.exception("apply-worker reader for run %s failed", self.run_id)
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
        try:
            rc: int | None = self._proc.wait(timeout=30)
        except Exception:  # noqa: BLE001
            rc = None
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
                    "apply-worker on_done hook failed for run %s", self.run_id
                )

    def _finalize_failed(self, rc: int | None) -> None:
        """The worker died without reporting a terminal run state — mark the run
        and any non-terminal tasks failed so polling/SSE see a terminal state."""
        err = f"apply worker exited (code={rc}) without a terminal run state"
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


def spawn_worker(
    job: WorkerJob,
    *,
    backend: Any,
    bus: Any | None,
    on_done: Callable[[WorkerHandle], None] | None = None,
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

    log_path = Path(job.scratch_dir) / f"worker-{job.run_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "ab")  # noqa: SIM115 - closed after Popen dups it
    spawned = False
    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            # Inherit the IPC write end + the liveness READ end. NOT life_w: if the
            # child held a write end, EOF would never fire when the API alone dies.
            pass_fds=(write_fd, life_r),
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
        log_file.close()
        if not spawned:
            os.close(life_w)

    assert proc.stdin is not None
    proc.stdin.write(job.model_dump_json().encode("utf-8"))
    proc.stdin.close()

    handle = WorkerHandle(
        run_id=job.run_id,
        proc=proc,
        read_fd=read_fd,
        backend=backend,
        bus=bus,
        on_done=on_done,
        liveness_write_fd=life_w,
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
        self._lock = threading.Lock()

    def spawn(
        self, job: WorkerJob, *, backend: GlobalBackend, bus: Any | None
    ) -> WorkerHandle:
        """Spawn + track an apply worker. The handle removes itself from the map
        when its run reaches a terminal state (via the reader thread's
        ``on_done``)."""
        handle = self._spawn(job, backend=backend, bus=bus, on_done=self._forget)
        with self._lock:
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

    def is_tracked(self, run_id: RunId) -> bool:
        """Whether a live worker for ``run_id`` is currently tracked — i.e. a
        subprocess holds the project DB read-write. ``project_db_locked`` uses this
        to decide whether a project-DB read must wait for an in-flight ingest."""
        with self._lock:
            return run_id in self._workers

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
        with self._lock:
            handles = list(self._workers.values())
        for handle in handles:
            try:
                handle.terminate()
            except Exception:  # noqa: BLE001 - best-effort shutdown
                pass
        if handles:
            time.sleep(grace_seconds)
            for handle in handles:
                try:
                    handle.kill()
                except Exception:  # noqa: BLE001 - best-effort shutdown
                    pass


__all__ = ["WorkerHandle", "WorkerSupervisor", "apply_event", "spawn_worker"]
