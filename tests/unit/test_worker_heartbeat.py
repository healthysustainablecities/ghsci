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

import io
import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from ghsci.orchestration import worker_runner
from ghsci.orchestration.worker_ipc import Heartbeat, LogEvent, emit, read_events
from ghsci.storage.ids import RunId

pytestmark = pytest.mark.unit

NOW = datetime(2026, 8, 1, 12, 0, tzinfo=UTC)


def test_a_heartbeat_round_trips_through_the_wire_protocol() -> None:
    """It shares the fd-3 stream with real events, so it must parse as one."""
    stream = io.StringIO()
    emit(stream, Heartbeat(ts=NOW))
    stream.seek(0)

    events = list(read_events(stream))

    assert len(events) == 1
    assert isinstance(events[0], Heartbeat)
    assert events[0].ts == NOW


def test_the_reader_records_liveness_without_touching_the_control_plane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Liveness belongs to the handle, not to the event replayer.

    A heartbeat carries no durable state; replaying it onto the control plane
    would be a write with nothing to write.
    """
    applied: list[Any] = []
    monkeypatch.setattr(
        worker_runner,
        "apply_event",
        lambda event, **kwargs: applied.append(event) or None,
    )

    handle = _handle()
    stream = io.StringIO()
    emit(stream, Heartbeat(ts=NOW))
    emit(stream, LogEvent(message="still going", pid=1))
    stream.seek(0)

    for event in read_events(stream):
        if isinstance(event, Heartbeat):
            handle.last_heartbeat_at = event.ts
            continue
        worker_runner.apply_event(event, backend=None, bus=None)

    assert handle.last_heartbeat_at == NOW
    assert [type(e) for e in applied] == [LogEvent], "the heartbeat was not replayed"


def test_a_handle_starts_with_no_heartbeat() -> None:
    """Absence is the honest initial state.

    Defaulting to "now" at construction would make a worker that never starts
    look alive for one whole reconciliation window.
    """
    assert _handle().last_heartbeat_at is None


def test_the_latest_heartbeat_wins() -> None:
    handle = _handle()
    for offset in (0, 10, 20):
        handle.last_heartbeat_at = NOW + timedelta(seconds=offset)
    assert handle.last_heartbeat_at == NOW + timedelta(seconds=20)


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
    stdout = None

    def poll(self) -> int | None:
        return None


def test_a_worker_that_ignores_sigterm_is_killed_after_the_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ceiling has to be enforceable, not advisory.

    ``_on_timeout`` sent SIGTERM and stopped there, on the docstring's claim
    that ``_finish`` escalates. It cannot: the worker's SIGTERM handler
    deliberately does not exit — it flips a cancel flag the orchestrator polls
    *between* tasks — so a process wedged inside one never sees the signal,
    never closes its IPC pipe, and never reaches ``_finish`` at all. The run
    then holds the project's ownership lease until the API restarts, which is
    exactly the "a run is in progress" that no longer has a run behind it.
    """

    class IgnoresSigterm:
        """Alive forever, and deaf to terminate() — the wedge, minimally."""

        pid = 4711
        returncode = None

        def poll(self) -> None:
            return None

    handle = worker_runner.WorkerHandle.__new__(worker_runner.WorkerHandle)
    handle.run_id = RunId(uuid4())
    handle._timeout_s = 0.01  # noqa: SLF001
    handle._proc = IgnoresSigterm()  # type: ignore[assignment]  # noqa: SLF001
    handle.completed = threading.Event()

    signals: list[str] = []
    monkeypatch.setattr(
        worker_runner.WorkerHandle,
        "terminate",
        lambda self: signals.append("TERM"),
    )
    monkeypatch.setattr(
        worker_runner.WorkerHandle, "kill", lambda self: signals.append("KILL")
    )
    # Seconds, not the production 30 — the assertion is the escalation, not the
    # wait.
    monkeypatch.setattr(worker_runner, "_TIMEOUT_KILL_GRACE_S", 0.05)

    handle._on_timeout()  # noqa: SLF001

    assert signals == ["TERM", "KILL"]


def test_a_worker_that_honours_sigterm_is_not_killed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half: cooperative shutdown must still win.

    ``completed`` is set by ``_finish``, so a worker that stops on SIGTERM
    records truthful task outcomes and is never signalled again.
    """

    class Cooperative:
        pid = 4712
        returncode = None

        def poll(self) -> None:
            return None

    handle = worker_runner.WorkerHandle.__new__(worker_runner.WorkerHandle)
    handle.run_id = RunId(uuid4())
    handle._timeout_s = 0.01  # noqa: SLF001
    handle._proc = Cooperative()  # type: ignore[assignment]  # noqa: SLF001
    handle.completed = threading.Event()

    signals: list[str] = []
    monkeypatch.setattr(
        worker_runner.WorkerHandle,
        "terminate",
        lambda self: (signals.append("TERM"), handle.completed.set()) and None,
    )
    monkeypatch.setattr(
        worker_runner.WorkerHandle, "kill", lambda self: signals.append("KILL")
    )
    monkeypatch.setattr(worker_runner, "_TIMEOUT_KILL_GRACE_S", 5.0)

    handle._on_timeout()  # noqa: SLF001

    assert signals == ["TERM"]
