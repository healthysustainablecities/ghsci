"""A fake apply worker for subprocess tests.

Mimics the real worker's IPC contract (read a WorkerJob from stdin, write
``worker_ipc`` events to the fd in ``GHSCI_WORKER_IPC_FD``) WITHOUT running the
real loader chain — so a test can exercise the spawn / pipe / reader-thread
wiring with a real child process, fast and deterministically.

Modes (via ``GHSCI_FAKE_WORKER_MODE``):
- ``success`` (default): emit a one-loader-task success sequence, exit 0.
- ``crash``: read the job, exit 139 WITHOUT a terminal event (simulates a
  SIGSEGV) — the API reader must then mark the run failed.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime
from uuid import uuid4


def main() -> int:
    from ghsci.orchestration.worker_ipc import (
        LogEvent,
        RunComplete,
        RunRunning,
        TaskComplete,
        TaskRunning,
        TasksPlanned,
        WorkerJob,
        emit,
    )
    from ghsci.storage.ids import TaskId
    from ghsci.storage.interfaces.task import TaskWrite

    job = WorkerJob.model_validate_json(sys.stdin.read())
    mode = os.environ.get("GHSCI_FAKE_WORKER_MODE", "success")
    if mode == "crash":
        # Die without opening/writing fd 3 → reader sees EOF + no terminal.
        os._exit(139)

    fd = int(os.environ["GHSCI_WORKER_IPC_FD"])
    out = os.fdopen(fd, "w", buffering=1)

    def now() -> datetime:
        return datetime.now(UTC)

    emit(out, LogEvent(message="fake worker up", pid=os.getpid()))
    tid = TaskId(uuid4())
    emit(
        out,
        TasksPlanned(
            tasks=[
                TaskWrite(
                    id=tid,
                    run_id=job.run_id,
                    kind="loader_step",
                    node_ref="fake.region.x",
                )
            ]
        ),
    )
    emit(out, RunRunning(run_id=job.run_id, started_at=now()))
    emit(out, TaskRunning(task_id=tid, started_at=now()))
    emit(out, TaskComplete(task_id=tid, status="succeeded", completed_at=now()))
    emit(out, RunComplete(run_id=job.run_id, status="succeeded", completed_at=now()))
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
