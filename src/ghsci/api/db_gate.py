"""Application-owned database execution gate.

Synchronous DB calls must never run on the asyncio event loop, and the number of
requests *waiting* for the DB — not only those executing — must be bounded so a
burst can't accumulate unbounded work or exhaust Starlette's shared threadpool.
That much is engine-independent. What differs by engine is what the execution
bound is FOR:

- On DuckDB, statements serialize process-wide anyway
  (``storage/duckdb/transactions.py`` — one ``_GLOBAL_LOCK``), so the limiter is
  purely a worker-thread resource cap; the real serializer is underneath it.
- On a server backend there is no global lock, and the pool's ``max_size`` is
  the true concurrency ceiling: execution slots above it don't add parallelism,
  they convert to opaque waits *inside* the pool, where the gate's admission
  timeout cannot see them. ``create_app_from_deployment`` therefore clamps the
  execution bound to the pool size for a non-embedded backend.

The gate is a thin AnyIO integration (no custom queue/scheduler/thread management):

- **Bounded, non-blocking admission.** At most ``max_pending`` requests are admitted
  (active + queued) via ``acquire_nowait()``; excess → HTTP 503 immediately, so nothing
  waits *outside* the bound.
- **Bounded off-loop execution.** Admitted callables run in a worker thread pool of at
  most ``max_concurrent_execution`` threads (a ``CapacityLimiter``). This bound is a
  *resource* cap on worker threads, NOT the DuckDB-safety serializer: DuckDB is already
  serialized process-wide by ``_GLOBAL_LOCK`` **per statement**
  (``storage/duckdb/transactions.py``), which every read/spatial statement acquires. The
  gate must NOT re-serialize at whole-handler granularity — doing so (a ``limiter`` of 1)
  lets one slow multi-statement handler (e.g. the Explore layers manifest build) hold the
  only slot for its entire duration and starve every other concurrent DB request into a
  503, even though ``_GLOBAL_LOCK`` would have let them interleave between statements. So
  the limiter is > 1: handlers run concurrently in threads and interleave on
  ``_GLOBAL_LOCK`` exactly as they did in Starlette's threadpool before the gate — just
  off the event loop and admission-bounded.
- **Bounded admission wait.** Waiting for a worker-thread slot is bounded by
  ``admission_timeout_s``. If the deadline fires *before the callable starts*, the
  queued call is cancelled and a 503 is returned. Once the callable has started it runs
  with ``abandon_on_cancel=False`` — shielded to completion — so a mutation always
  finishes or rolls back rather than being abandoned mid-flight.

Verified against AnyIO 4.14: ``move_on_after`` cancels the call while it waits for the
execution limiter; once the worker callable has started under ``abandon_on_cancel=False``
it completes normally despite the expired outer deadline.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

import anyio

from ghsci.api.errors import ProblemError

_log = logging.getLogger("ghsci.api.db_gate")

T = TypeVar("T")

_UNSET: Any = object()

# A DuckDB call slower than this is logged (query cost, distinct from admission wait).
_SLOW_EXECUTION_S = 1.0


class DbAdmissionError(ProblemError):
    """503 — the DB gate could not admit the request (pending full, or the admission
    deadline elapsed before execution started). Carries ``Retry-After: 1``.

    A problem like every other error. As an ``HTTPException`` it answered
    FastAPI's ``{"detail": {...}}`` instead: the refusal a deployment sends most
    often under load was the one outside problem+json."""

    http_status = 503
    problem_code = "db_unavailable"
    problem_title = "The database is busy"
    problem_detail = (
        "The server has as much database work queued as it accepts; retry shortly."
    )

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"db gate could not admit the request ({reason})")

    def problem_context(self) -> dict[str, Any] | None:
        return {"reason": self.reason}

    def problem_headers(self) -> dict[str, str] | None:
        return {"Retry-After": "1"}


class DbExecutionGate:
    """Per-application bound over the process-serialized DuckDB.

    One gate per FastAPI app instance (do not share across apps/tests). ``run`` is the
    single acquisition path — there is intentionally no separate "manual acquire then
    nested run" API, so ``/ready`` can probe with one ``run`` call without risking a
    non-reentrant double-acquire deadlock.
    """

    def __init__(
        self,
        *,
        max_pending: int,
        admission_timeout_s: float,
        max_concurrent_execution: int = 1,
    ) -> None:
        if max_pending < 1:
            raise ValueError("max_pending must be >= 1")
        if max_concurrent_execution < 1:
            raise ValueError("max_concurrent_execution must be >= 1")
        if max_concurrent_execution > max_pending:
            raise ValueError("max_concurrent_execution must be <= max_pending")
        # Bounds active+queued. acquire_nowait() → excess rejected immediately; this is
        # the correctness bound (not the counters below).
        self._pending = anyio.Semaphore(max_pending, max_value=max_pending)
        # Worker-thread pool cap (a RESOURCE bound, not the DuckDB serializer — that is
        # _GLOBAL_LOCK, per statement). > 1 so slow handlers don't starve others; see
        # the module docstring. Defaults to 1 for tests that assert admission semantics.
        self._execution = anyio.CapacityLimiter(max_concurrent_execution)
        self._admission_timeout_s = admission_timeout_s
        self._max_pending = max_pending
        self._max_concurrent_execution = max_concurrent_execution
        # Log-only snapshot counters — never used for admission decisions.
        self._in_gate = 0

    @property
    def snapshot(self) -> dict[str, Any]:
        """Cheap, lock-free view for readiness/observability (advisory counters)."""
        return {
            "max_pending": self._max_pending,
            "max_concurrent_execution": self._max_concurrent_execution,
            "in_gate": self._in_gate,
            "available_pending": int(self._pending.value),
            "admission_timeout_s": self._admission_timeout_s,
        }

    async def run(
        self,
        func: Callable[..., T],
        *args: Any,
        label: str = "db",
        timeout_s: float | None = None,
    ) -> T:
        """Run a synchronous DB callable off the event loop, under admission control.

        Raises ``DbAdmissionError`` (503) if the gate is full or the execution slot
        isn't obtained within the admission deadline. ``timeout_s`` overrides the
        default admission deadline (``/ready`` uses a short one).
        """
        deadline = self._admission_timeout_s if timeout_s is None else timeout_s
        try:
            self._pending.acquire_nowait()
        except anyio.WouldBlock:
            _log.warning(
                "db gate full (max_pending=%d) — rejecting %s", self._max_pending, label
            )
            raise DbAdmissionError("gate_full") from None

        self._in_gate += 1
        t0 = time.monotonic()
        # The worker records when the callable ACTUALLY starts executing, so we can
        # separate the two very different costs: waiting for a worker slot (admission)
        # vs the DuckDB query running (execution). Conflating them (logging t0→done as
        # "admission") hid slow queries behind a misleading "slow admission" line.
        started_at: list[float] = []
        result: Any = _UNSET

        def _timed(*call_args: Any) -> T:
            started_at.append(time.monotonic())
            return func(*call_args)

        try:
            with anyio.move_on_after(deadline):
                result = await anyio.to_thread.run_sync(
                    _timed, *args, limiter=self._execution, abandon_on_cancel=False
                )
            # ``result`` stays _UNSET only if the deadline fired before the callable
            # started (run_sync shields once started, so a started call always sets
            # ``result`` even past the deadline).
            if result is _UNSET:
                _log.warning(
                    "db gate admission timeout (%.2fs) for %s", deadline, label
                )
                raise DbAdmissionError("admission_timeout")
            done = time.monotonic()
            wait_s = (started_at[0] - t0) if started_at else (done - t0)
            exec_s = (done - started_at[0]) if started_at else 0.0
            if wait_s > deadline * 0.5:
                _log.info(
                    "db gate slow admission wait %.3fs for %s (waiting for a worker "
                    "slot; raise db_max_concurrent_execution if persistent)",
                    wait_s,
                    label,
                )
            if exec_s > _SLOW_EXECUTION_S:
                _log.info(
                    "db gate slow execution %.3fs for %s (the query itself)",
                    exec_s,
                    label,
                )
            return result  # type: ignore[no-any-return]
        finally:
            self._in_gate -= 1
            self._pending.release()


__all__ = ["DbAdmissionError", "DbExecutionGate"]
