"""Low-overhead, task-scoped pipeline performance telemetry."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token

from pydantic import BaseModel, ConfigDict, Field


class TaskPerformanceMetrics(BaseModel):
    """Versioned metrics persisted with one terminal workflow task."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = 1
    wall_seconds: float = Field(ge=0)
    phases: dict[str, float] = Field(default_factory=dict)
    db_wait_seconds: float = Field(default=0, ge=0)
    db_execute_seconds: float = Field(default=0, ge=0)
    db_statement_count: int = Field(default=0, ge=0)
    counters: dict[str, int] = Field(default_factory=dict)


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

    def snapshot(self) -> TaskPerformanceMetrics:
        wall = max(0.0, self._clock() - self._started)
        with self._lock:
            return TaskPerformanceMetrics(
                wall_seconds=wall,
                phases=dict(sorted(self._phases.items())),
                db_wait_seconds=self._db_wait,
                db_execute_seconds=self._db_execute,
                db_statement_count=self._db_statements,
                counters=dict(sorted(self._counters.items())),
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
