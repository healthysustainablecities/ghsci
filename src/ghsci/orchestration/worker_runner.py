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
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ghsci.orchestration.events import make_run_status_event, make_task_status_event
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
from ghsci.storage.interfaces.run import RunStatus

_log = logging.getLogger("ghsci.orchestration.worker_runner")

_NON_TERMINAL_TASK = ("pending", "ready", "running")


def apply_event(
    event: WorkerEvent, *, backend: Any, bus: Any | None
) -> RunStatus | None:
    """Apply one worker event to the real global ``backend`` and publish SSE on
    ``bus`` (may be ``None`` in tests without an SSE surface).

    Returns the terminal ``RunStatus`` when the event is a ``RunComplete``
    (so the caller knows a clean terminal was reached), else ``None``.
    """

    def _publish(ev: Any) -> None:
        if bus is not None:
            bus.publish(ev)

    if isinstance(event, TasksPlanned):
        backend.task.bulk_insert_tasks(event.tasks)
        return None
    if isinstance(event, RunRunning):
        backend.run.mark_run_running(event.run_id, started_at=event.started_at)
        _publish(make_run_status_event(event.run_id, "running"))
        return None
    if isinstance(event, TaskReady):
        backend.task.transition_ready([event.task_id])
        _publish(make_task_status_event(backend.task.get(event.task_id)))
        return None
    if isinstance(event, TaskRunning):
        row = backend.task.mark_task_running(event.task_id, started_at=event.started_at)
        _publish(make_task_status_event(row))
        return None
    if isinstance(event, TaskComplete):
        row = backend.task.complete_task(
            event.task_id,
            status=event.status,
            completed_at=event.completed_at,
            ingestion_run_id=event.ingestion_run_id,
            indicator_result_set_id=event.indicator_result_set_id,
            report_run_id=event.report_run_id,
            error=event.error,
        )
        _publish(make_task_status_event(row))
        return None
    if isinstance(event, RunComplete):
        backend.run.complete_run(
            event.run_id,
            status=event.status,
            completed_at=event.completed_at,
            error=event.error,
        )
        _publish(make_run_status_event(event.run_id, event.status))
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
        backend: Any,
        bus: Any | None,
        on_done: Callable[[WorkerHandle], None] | None = None,
    ) -> None:
        self.run_id = run_id
        self._proc = proc
        self._read_fd = read_fd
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
        """Request cooperative cancel (SIGTERM); the worker stops between tasks."""
        if self._proc.poll() is None:
            self._proc.terminate()

    def kill(self) -> None:
        if self._proc.poll() is None:
            self._proc.kill()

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

    def _finish(self) -> None:
        try:
            rc: int | None = self._proc.wait(timeout=30)
        except Exception:  # noqa: BLE001
            rc = None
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
        try:
            for task in self._backend.task.list_for_run(self.run_id):
                if task.status in _NON_TERMINAL_TASK:
                    self._backend.task.complete_task(
                        task.id, status="failed", completed_at=now, error=err
                    )
            self._backend.run.complete_run(
                self.run_id, status="failed", completed_at=now, error=err
            )
            self.terminal_status = "failed"
            if self._bus is not None:
                self._bus.publish(make_run_status_event(self.run_id, "failed"))
                self._bus.clear_cancellation(self.run_id)
        except Exception:
            _log.exception("failed to finalize crashed worker run %s", self.run_id)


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

    ``_argv`` overrides the worker command (tests use a fake worker process).
    """
    read_fd, write_fd = os.pipe()
    env = dict(os.environ)
    env["GHSCI_WORKER_IPC_FD"] = str(write_fd)
    argv = _argv or [sys.executable, "-m", "ghsci.orchestration.worker"]

    log_path = Path(job.scratch_dir) / f"worker-{job.run_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "ab")  # noqa: SIM115 - closed after Popen dups it
    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            pass_fds=(write_fd,),
            env=env,
        )
    finally:
        # Parent drops its copies: of the write end (so EOF fires when the child
        # exits) and of the log file (the child holds its own dup).
        os.close(write_fd)
        log_file.close()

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
    )
    handle.start()
    return handle


__all__ = ["WorkerHandle", "apply_event", "spawn_worker"]
