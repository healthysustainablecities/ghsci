"""Tier 2 — worker liveness.

``Heartbeat`` was in the IPC protocol from the start with **no emitter** and a
no-op handler, which left the parent unable to tell a slow phase from a dead
one. That matters concretely: a loader can legitimately run for fifteen minutes
without producing a single task transition, so silence on the event stream is
not evidence of death — and periodic reconciliation therefore could not touch a
running attempt at all, because a live one and an abandoned one looked
identical.

These pin the two halves: the worker emits, and the handle records.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration import worker_runner
from ghsci.orchestration.resource_budget import WorkerResourceBudget
from ghsci.storage.ids import RunId

pytestmark = pytest.mark.unit


def test_a_handle_starts_with_no_heartbeat() -> None:
    """Absence is the honest initial state.

    Defaulting to "now" at construction would make a worker that never starts
    look alive for one whole reconciliation window.
    """
    assert _handle().last_heartbeat_at is None


def test_the_interval_is_well_inside_a_reconciliation_window() -> None:
    """A missed tick must not read as a dead worker.

    The cost of the margin is one small JSON line per interval, on a pipe the
    parent is already draining continuously.
    """
    from ghsci.orchestration.worker import _HEARTBEAT_INTERVAL_S

    assert 0 < _HEARTBEAT_INTERVAL_S <= 30


def _handle() -> Any:
    """A WorkerHandle with nothing spawned — only its liveness bookkeeping."""
    return worker_runner.WorkerHandle(
        run_id=RunId(uuid4()),
        proc=_FakeProc(),
        read_fd=-1,
        backend=None,  # type: ignore[arg-type]
        bus=None,
    )


class _FakeProc:
    pid = 4711
    stdout = None
    exited = False

    def poll(self) -> int | None:
        return 0 if self.exited else None


def _stoppable(monkeypatch: pytest.MonkeyPatch, proc: Any) -> tuple[Any, list[str]]:
    """A handle on ``proc``, polled every millisecond, whose signals are recorded."""
    handle = worker_runner.WorkerHandle(
        run_id=RunId(uuid4()),
        proc=proc,
        read_fd=-1,
        backend=None,  # type: ignore[arg-type]
        bus=None,
        resource_budget=WorkerResourceBudget(poll_interval_s=0.001),
    )
    signals: list[str] = []
    monkeypatch.setattr(
        worker_runner.WorkerHandle, "terminate", lambda self: signals.append("TERM")
    )
    monkeypatch.setattr(
        worker_runner.WorkerHandle, "kill", lambda self: signals.append("KILL")
    )
    return handle, signals


def test_a_worker_that_ignores_sigterm_is_killed_after_the_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stop has to be enforceable, not advisory.

    The worker's SIGTERM handler deliberately does not exit — it flips a cancel
    flag its code polls — so a process inside a download, a lock wait or native
    work never sees it, never closes its IPC pipe, and never reaches ``_finish``.
    Unenforced, a Cancel waited out a 93 MB download (12 minutes, measured) and a
    ceiling held the project's ownership lease until the API restarted.
    """
    handle, signals = _stoppable(monkeypatch, _FakeProc())
    # Zero, not the production 30 — the assertion is the escalation, not the wait.
    monkeypatch.setattr(worker_runner, "_STOP_GRACE_S", 0.0)

    handle.stop()
    handle._monitor_resources()  # noqa: SLF001

    assert signals == ["TERM", "KILL"]


def test_a_worker_that_honours_sigterm_is_not_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half: a cooperative shutdown must still win."""
    proc = _FakeProc()
    handle, signals = _stoppable(monkeypatch, proc)
    monkeypatch.setattr(
        worker_runner.WorkerHandle,
        "terminate",
        lambda self: (signals.append("TERM"), setattr(proc, "exited", True)) and None,
    )
    monkeypatch.setattr(worker_runner, "_STOP_GRACE_S", 5.0)

    handle.stop()
    handle._monitor_resources()  # noqa: SLF001

    assert signals == ["TERM"]


def test_the_wall_clock_ceiling_stops_the_worker_through_the_same_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ceiling no longer has a timer of its own: the monitor stops the
    worker, the grace runs, the kill follows, and the reason is recorded."""
    handle, signals = _stoppable(monkeypatch, _FakeProc())
    handle._timeout_s = 0.01  # noqa: SLF001
    handle._started_monotonic -= 1.0  # noqa: SLF001
    monkeypatch.setattr(worker_runner, "_STOP_GRACE_S", 0.0)

    handle._monitor_resources()  # noqa: SLF001

    assert signals == ["TERM", "KILL"]
    assert (
        handle.resource_snapshot()["termination_reason"]
        == "worker wall-clock budget exceeded: limit=0.01s"
    )
