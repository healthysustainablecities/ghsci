"""Per-run cancellation flags for the orchestrator.

``POST /workflow-runs/{id}/cancel`` flips a per-run cancellation flag the
orchestrator polls between tasks. (The bus once also published run and task
events for an SSE stream; that stream was removed, and progress is polled from
stored state — ``12_ORCHESTRATION.md`` "Progress reporting".)

v1 is single-process (per ``02_DATABASE_ARCHITECTURE.md`` "single-
tenant single-machine"), so a thread-safe in-memory cancellation flag
is sufficient. Multi-worker uvicorn or v2 multi-process needs a shared
store for it.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Protocol

from ghsci.storage.ids import RunId


class CancellationSignal(Protocol):
    """Whether a run has been asked to stop.

    Interrogable state that the orchestrator polls between tasks. In this process
    it is a flag on :class:`OrchestrationEventBus`; in the worker it is a local
    flag set by a SIGTERM handler; in a hosted edition it becomes a read of
    ``runs.cancel_requested``. Three different mechanisms, one question.
    """

    def request_cancel(self, run_id: RunId) -> None: ...

    def is_cancelled(self, run_id: RunId) -> bool: ...

    def clear_cancellation(self, run_id: RunId) -> None: ...


class OrchestrationEventBus:
    """Process-singleton per-run cancellation flags.

    One instance lives on ``app.state.event_bus`` (production) or
    is constructed per-test (test harness). The Orchestrator takes
    it as a constructor argument and checks cancellation between tasks;
    the API's cancel endpoint requests cancel.
    """

    def __init__(self) -> None:
        self._cancellation: dict[RunId, threading.Event] = {}
        self._lock = threading.Lock()

    def request_cancel(self, run_id: RunId) -> None:
        """Idempotent: a second cancel request is a no-op."""
        with self._lock:
            self._cancellation.setdefault(run_id, threading.Event()).set()

    def is_cancelled(self, run_id: RunId) -> bool:
        with self._lock:
            evt = self._cancellation.get(run_id)
        return evt is not None and evt.is_set()

    def clear_cancellation(self, run_id: RunId) -> None:
        """Called once the run reaches a terminal status to free
        the flag — keeping it forever leaks memory under churn."""
        with self._lock:
            self._cancellation.pop(run_id, None)


if TYPE_CHECKING:  # pragma: no cover - conformance is checked, never executed
    _cancellation: CancellationSignal = OrchestrationEventBus()
