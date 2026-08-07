"""Low-overhead, task-scoped pipeline performance telemetry.

Phase-name convention: a dotted name (``persist_results.insert``) is a nested
breakdown of its top-level parent (``persist_results``) and is EXCLUDED from
wall-time reconciliation — consumers summing phases against ``wall_seconds``
must sum only undotted names. Undotted phases are recorded exclusively (a
span containing another top-level phase subtracts it), so their sum
approximates task wall time.
"""

from __future__ import annotations

import resource
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

from pydantic import BaseModel, ConfigDict, Field


class TaskPerformanceMetrics(BaseModel):
    """Versioned metrics persisted with one terminal workflow task."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = 2
    wall_seconds: float = Field(ge=0)
    phases: dict[str, float] = Field(default_factory=dict)
    db_wait_seconds: float = Field(default=0, ge=0)
    db_execute_seconds: float = Field(default=0, ge=0)
    db_statement_count: int = Field(default=0, ge=0)
    counters: dict[str, int] = Field(default_factory=dict)
    # Byte-valued RSS samples (``rss_start_bytes``, ``rss_end_bytes``,
    # ``ru_maxrss_bytes``). Empty unless the task opted in via
    # ``sample_memory`` — keeps snapshots deterministic for clock-injected
    # tests. ``ru_maxrss`` is a process-lifetime high-water mark, so per-task
    # deltas attribute growth, not exclusive per-task peaks.
    memory: dict[str, int] = Field(default_factory=dict)


def _process_memory() -> tuple[int, int]:
    """``(current_rss_bytes, ru_maxrss_bytes)``; macOS reports ru_maxrss in
    bytes, Linux in KiB."""
    import psutil

    rss = int(psutil.Process().memory_info().rss)
    maxrss = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if sys.platform != "darwin":
        maxrss *= 1024
    return rss, maxrss


class TaskPerformanceRecorder:
    """Mutable recorder whose snapshot is the immutable persistence model."""

    def __init__(self, *, clock: Callable[[], float] = time.perf_counter) -> None:
        self._clock = clock
        self._started = clock()
        self._phases: dict[str, float] = {}
        self._db_wait = 0.0
        self._db_execute = 0.0
        self._db_statements = 0
        self._counters: dict[str, int] = {}
        self._memory: dict[str, int] = {}
        self._lock = threading.Lock()

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        started = self._clock()
        try:
            yield
        finally:
            self.add_phase(name, self._clock() - started)

    def add_phase(self, name: str, seconds: float) -> None:
        with self._lock:
            self._phases[name] = self._phases.get(name, 0.0) + max(0.0, seconds)

    def record_db(self, *, wait_seconds: float, execute_seconds: float) -> None:
        with self._lock:
            self._db_wait += max(0.0, wait_seconds)
            self._db_execute += max(0.0, execute_seconds)
            self._db_statements += 1

    def record_db_wait(self, seconds: float) -> None:
        """Attribute transaction-lock queueing without inventing a statement."""
        with self._lock:
            self._db_wait += max(0.0, seconds)

    def increment(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def phase_total(self, name: str) -> float:
        """Accumulated seconds recorded under ``name`` so far (0.0 if none).
        Lets an enclosing span subtract already-attributed inner phases so
        top-level phases stay exclusive (see module docstring)."""
        with self._lock:
            return self._phases.get(name, 0.0)

    def sample_memory(self, label: str) -> None:
        """Opt into RSS sampling: record ``rss_<label>_bytes`` now; the final
        ``snapshot()`` then appends ``rss_end_bytes`` + ``ru_maxrss_bytes``.
        Never called → ``memory`` stays empty and snapshots stay deterministic."""
        rss, _ = _process_memory()
        with self._lock:
            self._memory[f"rss_{label}_bytes"] = rss

    def snapshot(self) -> TaskPerformanceMetrics:
        wall = max(0.0, self._clock() - self._started)
        with self._lock:
            memory = dict(self._memory)
        if memory:
            rss, maxrss = _process_memory()
            memory["rss_end_bytes"] = rss
            memory["ru_maxrss_bytes"] = maxrss
        with self._lock:
            return TaskPerformanceMetrics(
                wall_seconds=wall,
                phases=dict(sorted(self._phases.items())),
                db_wait_seconds=self._db_wait,
                db_execute_seconds=self._db_execute,
                db_statement_count=self._db_statements,
                counters=dict(sorted(self._counters.items())),
                memory=dict(sorted(memory.items())),
            )


_CURRENT: ContextVar[TaskPerformanceRecorder | None] = ContextVar(
    "ghsci_task_performance_recorder", default=None
)


@contextmanager
def bind_task_performance(recorder: TaskPerformanceRecorder) -> Iterator[None]:
    token: Token[TaskPerformanceRecorder | None] = _CURRENT.set(recorder)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def current_task_performance() -> TaskPerformanceRecorder | None:
    return _CURRENT.get()


@contextmanager
def task_performance_phase(name: str) -> Iterator[None]:
    recorder = _CURRENT.get()
    if recorder is None:
        yield
        return
    with recorder.phase(name):
        yield


__all__ = [
    "TaskPerformanceMetrics",
    "TaskPerformanceRecorder",
    "bind_task_performance",
    "current_task_performance",
    "task_performance_phase",
]
