"""Deterministic semantics of the DuckDB execution gate (ghsci.api.db_gate).

Proves the guarantees the incident fix depends on:
- synchronous work runs OFF the event-loop thread;
- admission is bounded (excess → 503 immediately, not an unbounded queue);
- the admission deadline returns 503 when an execution slot isn't obtained;
- a request cancelled *before* its callable starts never executes;
- a callable that has *started* completes despite an expired outer deadline.

Cross-thread coordination uses ``threading.Event`` (thread-safe) with bounded
waits — no ``sleep``-based races, no chance of deadlocking the suite.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from ghsci.api.db_gate import DbAdmissionError, DbExecutionGate

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

_BOUND = 5.0  # generous CI-safe upper bound for any single wait


async def _wait_event(ev: threading.Event) -> None:
    """Await a thread-set Event without blocking the event loop."""
    await asyncio.get_running_loop().run_in_executor(None, ev.wait, _BOUND)


async def test_run_executes_off_the_event_loop() -> None:
    gate = DbExecutionGate(max_pending=4, admission_timeout_s=1.0)
    main = threading.get_ident()
    seen: dict[str, int] = {}

    def fn() -> int:
        seen["tid"] = threading.get_ident()
        return 7

    assert await gate.run(fn, label="t") == 7
    assert seen["tid"] != main  # ran on a worker thread, not the loop thread


async def test_pending_bound_rejects_excess_with_503() -> None:
    gate = DbExecutionGate(max_pending=1, admission_timeout_s=_BOUND)
    started = threading.Event()
    release = threading.Event()

    def blocker() -> str:
        started.set()
        release.wait(_BOUND)
        return "done"

    t1 = asyncio.create_task(gate.run(blocker, label="blocker"))
    await _wait_event(started)  # pending slot (max 1) + execution slot now held

    with pytest.raises(DbAdmissionError) as exc:
        await gate.run(lambda: "second", label="second")
    assert exc.value.http_status == 503
    assert exc.value.problem_headers() == {"Retry-After": "1"}
    assert exc.value.problem_context() == {"reason": "gate_full"}

    release.set()
    assert await t1 == "done"


async def test_admission_deadline_returns_503() -> None:
    gate = DbExecutionGate(max_pending=4, admission_timeout_s=0.2)
    started = threading.Event()
    release = threading.Event()

    def blocker() -> str:
        started.set()
        release.wait(_BOUND)
        return "done"

    t1 = asyncio.create_task(gate.run(blocker, label="blocker"))
    await _wait_event(started)  # execution slot held; pending has room

    ran = threading.Event()
    with pytest.raises(DbAdmissionError) as exc:
        # Admitted (pending free) but can't get the execution slot in 0.2s → 503.
        await gate.run(lambda: ran.set(), label="second")
    assert exc.value.http_status == 503
    assert exc.value.problem_context() == {"reason": "admission_timeout"}
    assert not ran.is_set()  # never started

    release.set()
    assert await t1 == "done"


async def test_cancel_before_start_never_executes() -> None:
    gate = DbExecutionGate(max_pending=4, admission_timeout_s=_BOUND)
    started = threading.Event()
    release = threading.Event()
    victim_ran = threading.Event()

    def blocker() -> str:
        started.set()
        release.wait(_BOUND)
        return "done"

    t1 = asyncio.create_task(gate.run(blocker, label="blocker"))
    await _wait_event(started)  # execution slot held → the victim will queue

    t2 = asyncio.create_task(gate.run(lambda: victim_ran.set(), label="victim"))
    # Let t2 reach the execution-slot wait, then cancel it while it waits.
    for _ in range(50):
        await asyncio.sleep(0)
    t2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t2

    release.set()
    await t1
    assert not victim_ran.is_set()  # cancelled-while-waiting → callable never ran
    # And the pending slot the victim held was released, so the gate still admits.
    assert await gate.run(lambda: "ok", label="after") == "ok"


async def test_concurrent_execution_does_not_starve() -> None:
    # Regression: with execution concurrency > 1, a slow handler must NOT hold the
    # only slot and starve other DB requests. (The 2026-07-14 incident: the ~25s
    # layers-manifest build under CapacityLimiter(1) starved projects:list /
    # analysis:state into 503s.) With >1 slot they interleave — under the old
    # single-slot gate this test would block on the slow op until release.
    gate = DbExecutionGate(
        max_pending=8, admission_timeout_s=_BOUND, max_concurrent_execution=3
    )
    slow_started = threading.Event()
    release = threading.Event()

    def slow() -> str:
        slow_started.set()
        release.wait(_BOUND)
        return "slow"

    slow_task = asyncio.create_task(gate.run(slow, label="slow"))
    await _wait_event(slow_started)  # slow holds 1 of 3 execution slots

    # Two fast ops complete WHILE the slow op still holds its slot — no starvation.
    fast = await asyncio.gather(
        gate.run(lambda: "a", label="a"),
        gate.run(lambda: "b", label="b"),
    )
    assert fast == ["a", "b"]
    assert not release.is_set()  # slow was never released; it's still running

    release.set()
    assert await slow_task == "slow"


async def test_started_call_completes_despite_expired_deadline() -> None:
    # A callable that has already started must finish (abandon_on_cancel=False),
    # even though it runs longer than the admission deadline.
    gate = DbExecutionGate(max_pending=2, admission_timeout_s=0.1)
    finished = threading.Event()
    go = threading.Event()

    def slow() -> str:
        go.wait(_BOUND)  # runs well past the 0.1s deadline
        finished.set()
        return "completed"

    task = asyncio.create_task(gate.run(slow, label="slow"))
    for _ in range(50):
        await asyncio.sleep(0)  # let it start executing
    go.set()
    assert await task == "completed"
    assert finished.is_set()
