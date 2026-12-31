"""Tier 2 — WorkerHandle process-group teardown + spawn_worker liveness wiring.

Covers the subprocess-lifecycle parts not exercised by the in-process path:
``terminate()``/``kill()`` signal the worker's PROCESS GROUP (so native children
are reaped too), and ``spawn_worker`` wires the parent-liveness pipe + its own
session. The full spawn/reader path is in ``tests/integration/test_worker_subprocess``;
the real orphan self-exit is in ``tests/e2e/test_worker_orphan_self_exit``.
"""

from __future__ import annotations

import os
import signal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

import ghsci.orchestration.worker_runner as worker_runner
from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.orchestration.worker_runner import WorkerHandle, spawn_worker
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId


class _FakeProc:
    def __init__(self, pid: int = 4242, *, alive: bool = True) -> None:
        self.pid = pid
        self._alive = alive
        self.stdin: Any = None

    def poll(self) -> int | None:
        return None if self._alive else 0


def _handle(proc: Any) -> WorkerHandle:
    # read_fd=-1 + start() never called ⇒ no reader thread touches the dummy fd.
    return WorkerHandle(
        run_id=RunId(uuid4()), proc=proc, read_fd=-1, backend=None, bus=None
    )


@pytest.mark.unit
def test_terminate_then_kill_signal_the_process_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(worker_runner.os, "getpgid", lambda pid: pid)  # group == pid
    monkeypatch.setattr(
        worker_runner.os, "killpg", lambda pgid, sig: calls.append((pgid, sig))
    )
    handle = _handle(_FakeProc(pid=9999))

    handle.terminate()
    handle.kill()

    assert calls == [(9999, signal.SIGTERM), (9999, signal.SIGKILL)]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("stop_reason", "status", "error"),
    [
        # A cancel that had to be killed reads as the cancel it was.
        ("cancel", "cancelled", None),
        # A breached ceiling keeps its measured reason.
        (
            "worker memory budget exceeded: rss=2 limit=1 bytes",
            "failed",
            "worker memory budget exceeded: rss=2 limit=1 bytes",
        ),
        # A crash nobody asked for keeps the exit code.
        (None, "failed", "data-preparation worker exited (code=-9)"),
    ],
)
def test_a_worker_that_exits_without_reporting_is_settled(
    monkeypatch: pytest.MonkeyPatch,
    stop_reason: str | None,
    status: str,
    error: str | None,
) -> None:
    tasks = [
        SimpleNamespace(id="running", status="running"),
        SimpleNamespace(id="done", status="succeeded"),
        SimpleNamespace(id="waiting", status="pending"),
    ]
    settled: list[tuple[str, str, str | None]] = []
    backend = SimpleNamespace(
        run=None,
        task=SimpleNamespace(
            list_for_run=lambda run_id: tasks,
            complete_task=lambda task_id, **kw: settled.append(
                (task_id, kw["status"], kw["error"])
            ),
        ),
    )
    finalized: dict[str, Any] = {}
    monkeypatch.setattr(
        worker_runner, "finalize_run", lambda **kw: finalized.update(kw)
    )
    monkeypatch.setattr(WorkerHandle, "terminate", lambda self: None)
    handle = WorkerHandle(
        run_id=RunId(uuid4()), proc=_FakeProc(), read_fd=-1, backend=backend, bus=None
    )
    if stop_reason == "cancel":
        handle.stop()
    elif stop_reason is not None:
        handle.stop(stop_reason)

    handle._finalize_unreported(-9)  # noqa: SLF001

    assert finalized["status"] == status
    assert handle.terminal_status == status
    # What was cut did not finish, and says why the worker stopped; what never
    # started did not run. Failing it too listed every later step as a failed one.
    unstarted = "cancelled" if status == "cancelled" else "skipped"
    assert settled == [
        ("running", status, finalized["error"]),
        ("waiting", unstarted, finalized["error"]),
    ]
    if error is None:
        assert finalized["error"] is None
    else:
        assert finalized["error"].startswith(error)


@pytest.mark.unit
def test_no_signal_when_worker_already_exited(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(worker_runner.os, "killpg", lambda *a: calls.append(a))
    handle = _handle(_FakeProc(alive=False))  # poll() ⇒ exited

    handle.terminate()
    handle.kill()

    assert calls == []  # never signal a dead process


@pytest.mark.unit
def test_signal_swallows_process_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker_runner.os, "getpgid", lambda pid: pid)

    def boom(_pgid: int, _sig: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(worker_runner.os, "killpg", boom)
    handle = _handle(_FakeProc())

    handle.terminate()  # the group raced to exit — must not raise
    handle.kill()


@pytest.mark.unit
def test_spawn_worker_wires_liveness_pipe_and_own_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    class _StdIn:
        def write(self, _b: bytes) -> None:
            captured["payload"] = WorkerJob.model_validate_json(_b)

        def close(self) -> None: ...

    class _PopenStub:
        def __init__(self) -> None:
            self.pid = 1234
            self.stdin = _StdIn()

    def fake_popen(argv: Any, **kwargs: Any) -> _PopenStub:
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return _PopenStub()

    monkeypatch.setattr(worker_runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(WorkerHandle, "start", lambda self: None)  # no reader thread

    from ghsci.principal import acting_as
    from ghsci.settings.deployment import DeploymentConfig

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "backend": "postgres",
                "dsn": "postgresql://owner-secret",
                "app_dsn": "postgresql://runtime-secret",
                "maintenance_dsn": "postgresql://maintenance-secret",
                "reference_dir": str(tmp_path / "reference"),
            }
        }
    )
    for key in ("DSN", "APP_DSN", "MAINTENANCE_DSN"):
        monkeypatch.setenv("GHSCI_STORAGE__" + key, "must-not-be-inherited")
    monkeypatch.setenv("GHSCI_MIGRATION_DSN", "must-not-be-inherited")
    job = WorkerJob(
        run_id=RunId(uuid4()),
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        config_json="{}",
        deployment_json=deployment.model_dump_json(context={"reveal_secrets": True}),
        scratch_dir=str(tmp_path / "scratch"),
        code_version="test",
    )
    principal = str(uuid4())
    with acting_as(principal):
        handle = spawn_worker(job, backend=None, bus=None)
    try:
        kw = captured["kwargs"]
        payload = captured["payload"]
        assert payload.principal_id == principal
        assert handle._principal_id == principal
        assert "owner-secret" not in payload.deployment_json
        assert "maintenance-secret" not in payload.deployment_json
        runtime = DeploymentConfig.model_validate_json(payload.deployment_json).storage
        assert runtime.dsn.get_secret_value() == "postgresql://runtime-secret"
        assert runtime.runtime_role == "application"
        assert not runtime.migrate_on_start
        assert runtime.maintenance_dsn is None and runtime.app_dsn is None
        assert "must-not-be-inherited" not in kw["env"].values()
        # Loaders read this from their own environment (``_grdi.directory``).
        assert kw["env"]["GHSCI_STORAGE__REFERENCE_DIR"] == str(tmp_path / "reference")
        assert kw["start_new_session"] is True
        assert "GHSCI_PARENT_LIVENESS_FD" in kw["env"]
        assert "GHSCI_WORKER_IPC_FD" in kw["env"]
        # both inherited fds (IPC write end + liveness read end) are passed
        assert len(kw["pass_fds"]) == 2
        # the parent kept the liveness WRITE end on the handle
        assert handle._liveness_write_fd is not None
    finally:
        handle._close_liveness()
        try:
            os.close(handle._read_fd)
        except OSError:
            pass


@pytest.mark.unit
def test_cancel_only_becomes_visible_after_worker_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An immediate retry can acquire DuckDB as soon as cancellation is visible."""
    from datetime import UTC, datetime

    order: list[str] = []
    run_id = RunId(uuid4())
    event = worker_runner.RunComplete(
        run_id=run_id, status="cancelled", completed_at=datetime.now(UTC)
    )

    def wait(timeout: int) -> int:
        order.append("reaped")
        return 0

    def finalize(**kwargs: Any) -> str:
        assert kwargs["completed_at"] == event.completed_at
        order.append(kwargs["status"])
        return "cancelled"

    read_fd, write_fd = os.pipe()
    with os.fdopen(write_fd, "w") as stream:
        print(event.model_dump_json(), file=stream)
    monkeypatch.setattr(worker_runner, "finalize_run", finalize)
    handle = WorkerHandle(
        run_id=run_id,
        proc=SimpleNamespace(wait=wait, pid=4242),
        read_fd=read_fd,
        backend=SimpleNamespace(run=None),
        bus=None,
    )
    handle._read_until_eof()  # noqa: SLF001
    assert order == ["reaped", "cancelled"]
    assert handle.terminal_status == "cancelled"
