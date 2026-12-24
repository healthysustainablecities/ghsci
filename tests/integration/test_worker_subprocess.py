"""Tier 3 — apply worker as a real subprocess (spawn + fd-3 pipe + reader).

Drives ``spawn_worker`` with a FAKE worker process (``tests._support
.fake_apply_worker``) so the spawn/pipe/reader-thread/crash-handling wiring is
exercised end-to-end with an actual child process — fast + deterministic, no
real loader chain. (The real worker running the real apply is covered by the
live verification.)
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.orchestration.worker_runner import spawn_worker
from ghsci.settings import DeploymentConfig
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from tests._support.progress import plane_progress

pytestmark = pytest.mark.integration

_FAKE_WORKER = [sys.executable, "-m", "tests._support.fake_apply_worker"]


def _job(run_id: Any, pid: ProjectId, tmp_path: Path) -> WorkerJob:
    dep = DeploymentConfig.model_validate({"storage": {"data_dir": str(tmp_path)}})
    return WorkerJob(
        run_id=run_id,
        project_id=pid,
        config_snapshot_id=run_id,  # unused by the fake worker
        config_json="{}",
        deployment_json=dep.model_dump_json(),
        scratch_dir=str(tmp_path / "scratch"),
        code_version="test",
    )


def _open_run(plane: SqliteControlPlane, pid: ProjectId) -> tuple[Any, Any]:
    """The phase run the worker reports into, and the progress port over it."""
    progress = plane_progress(plane, pid)
    return progress, progress.run.get(RunId(UUID(progress.phase_run_id)))


@pytest.mark.integration
def test_spawn_worker_success_applies_events_in_separate_process(
    plane: SqliteControlPlane, tmp_path: Path
) -> None:
    pid = ProjectId(uuid4())
    progress, run = _open_run(plane, pid)

    handle = spawn_worker(
        _job(run.id, pid, tmp_path), backend=progress, bus=None, _argv=_FAKE_WORKER
    )
    assert handle.wait(timeout=30), "worker did not reach terminal in time"
    assert handle.terminal_status == "succeeded"
    # Ran in a DIFFERENT process.
    assert handle.pid != 0
    # The reader materialized the worker's events onto the phase run.
    assert progress.run.get(run.id).status == "succeeded"
    tasks = progress.task.list_for_run(run.id)
    assert len(tasks) == 1 and tasks[0].status == "succeeded"


@pytest.mark.integration
def test_spawn_worker_crash_marks_run_failed(
    plane: SqliteControlPlane, tmp_path: Path, monkeypatch: Any
) -> None:
    pid = ProjectId(uuid4())
    progress, run = _open_run(plane, pid)

    monkeypatch.setenv("GHSCI_FAKE_WORKER_MODE", "crash")
    handle = spawn_worker(
        _job(run.id, pid, tmp_path), backend=progress, bus=None, _argv=_FAKE_WORKER
    )
    assert handle.wait(timeout=30)
    # A worker that died without a terminal event must leave the run failed,
    # not stranded running — so the API never blocks subsequent applies.
    assert handle.terminal_status == "failed"
    assert progress.run.get(run.id).status == "failed"


@pytest.mark.integration
def test_a_worker_that_fails_before_dispatch_leaves_a_run_incident(
    plane: SqliteControlPlane, tmp_path: Path
) -> None:
    """The REAL worker, given a configuration it cannot even read.

    Nothing has a task yet when preparation fails (the resolver refusing the
    configuration fails the same way), so only a run-scoped incident can tell
    the failure screen why; the crash guard used to report the run failed
    without one.
    """
    pid = ProjectId(uuid4())
    progress, run = _open_run(plane, pid)

    handle = spawn_worker(_job(run.id, pid, tmp_path), backend=progress, bus=None)
    assert handle.wait(timeout=60), "worker did not reach terminal in time"
    assert progress.run.get(run.id).status == "failed"
    incident = plane.incident.root_for_run(str(run.id))
    assert incident is not None, "the worker's crash guard recorded no incident"
    assert incident.task_id is None
    assert incident.component == "worker"
    assert incident.technical_summary


_SLEEPER = [
    sys.executable,
    "-c",
    "import json, os, signal, sys, time\n"
    "from datetime import datetime, timezone\n"
    "job = json.loads(sys.stdin.read())\n"
    "signal.signal(signal.SIGTERM, lambda *a: None)\n"
    "out = os.fdopen(int(os.environ['GHSCI_WORKER_IPC_FD']), 'w', buffering=1)\n"
    "out.write(json.dumps({'type': 'run_running', 'run_id': job['run_id'],\n"
    "    'started_at': datetime.now(timezone.utc).isoformat()}) + '\\n')\n"
    "time.sleep(60)\n",
]


def _wait_until(condition: Any, timeout: float = 10.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert condition()


@pytest.mark.integration
def test_another_runs_scratch_files_do_not_count_against_this_worker(
    plane: SqliteControlPlane, tmp_path: Path
) -> None:
    from ghsci.orchestration.resource_budget import WorkerResourceBudget

    pid = ProjectId(uuid4())
    progress, run = _open_run(plane, pid)
    handle = spawn_worker(
        _job(run.id, pid, tmp_path),
        backend=progress,
        bus=None,
        resource_budget=WorkerResourceBudget(
            scratch_bytes=100_000, poll_interval_s=0.25
        ),
        _argv=_SLEEPER,
    )
    try:
        other = tmp_path / "scratch" / str(uuid4())
        other.mkdir(parents=True)
        (other / "spill.bin").write_bytes(b"x" * 400_000)
        assert not handle.wait(timeout=1.5)
        assert handle._termination_reason is None  # noqa: SLF001
    finally:
        handle.kill()
        handle.wait(timeout=10)


@pytest.mark.integration
def test_a_download_progress_write_that_fails_does_not_fail_the_run(
    plane: SqliteControlPlane, tmp_path: Path, monkeypatch: Any
) -> None:
    from uuid import UUID as _UUID

    from ghsci.orchestration.worker_ipc import TaskDownloadProgress
    from ghsci.orchestration.worker_runner import apply_event

    pid = ProjectId(uuid4())
    progress, _run = _open_run(plane, pid)

    def busy(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(progress, "record_download_progress", busy)
    event = TaskDownloadProgress(task_id=_UUID(int=1), bytes_done=1, bytes_total=2)
    assert apply_event(event, backend=progress, bus=None) is None
