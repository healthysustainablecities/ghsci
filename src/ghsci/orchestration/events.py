"""In-process event bus for the orchestrator.

- The orchestrator publishes typed events as run/task transitions
  happen. Nothing subscribes to them in this process since the SSE
  endpoint was removed (``12_ORCHESTRATION.md`` "Progress reporting"):
  progress is polled from stored state.
- ``POST /workflow-runs/{id}/cancel`` flips a per-run cancellation
  flag the orchestrator polls between tasks.

v1 is single-process (per ``02_DATABASE_ARCHITECTURE.md`` "single-
tenant single-machine"), so a thread-safe in-memory cancellation flag
is sufficient. Multi-worker uvicorn or v2 multi-process needs a shared
store for it.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.run import RunStatus
from ghsci.storage.interfaces.task import TaskKind, TaskStatus


class RunStatusEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["run_status"] = "run_status"
    run_id: RunId
    status: RunStatus
    emitted_at: datetime


class TaskStatusEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: Literal["task_status"] = "task_status"
    run_id: RunId
    task_id: TaskId
    kind: TaskKind
    node_ref: str
    status: TaskStatus
    started_at: datetime | None = None
    completed_at: datetime | None = None
    ingestion_run_id: IngestionRunId | None = None
    indicator_result_set_id: IndicatorResultSetId | None = None
    emitted_at: datetime


OrchestrationEvent = RunStatusEvent | TaskStatusEvent


class EventPublisher(Protocol):
    """Emits orchestration events. P0 seam 4 of ADR 0007 (v2 README §11.E)."""

    def publish(self, event: OrchestrationEvent) -> None: ...


class CancellationSignal(Protocol):
    """Whether a run has been asked to stop.

    Split out from the event bus because it is not an event at all — it is
    interrogable state that the orchestrator polls between tasks. In this process
    it happens to be a flag on the same object that publishes events; in the
    worker it is a local flag set by a SIGTERM handler; in a hosted edition it
    becomes a read of ``runs.cancel_requested``. Three different mechanisms, one
    question.
    """

    def request_cancel(self, run_id: RunId) -> None: ...

    def is_cancelled(self, run_id: RunId) -> bool: ...

    def clear_cancellation(self, run_id: RunId) -> None: ...


class OrchestratorBus(EventPublisher, CancellationSignal, Protocol):
    """What the orchestrator and the run finaliser actually need: publish, and ask
    whether to stop."""


class OrchestrationEventBus:
    """Process-singleton event publisher + per-run cancellation flags.

    One instance lives on ``app.state.event_bus`` (production) or
    is constructed per-test (test harness). The Orchestrator takes
    it as a constructor argument and uses it to publish + check
    cancellation; the API's cancel endpoint requests cancel.
    """

    def __init__(self) -> None:
        self._cancellation: dict[RunId, threading.Event] = {}
        self._lock = threading.Lock()

    def publish(self, event: OrchestrationEvent) -> None:
        """Nothing subscribes in this process, so the event goes nowhere."""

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


def _now() -> datetime:
    return datetime.now(UTC)


def make_run_status_event(run_id: RunId, status: RunStatus) -> RunStatusEvent:
    return RunStatusEvent(run_id=run_id, status=status, emitted_at=_now())


def make_task_status_event(task_row: Any) -> TaskStatusEvent:
    return TaskStatusEvent(
        run_id=task_row.run_id,
        task_id=task_row.id,
        kind=task_row.kind,
        node_ref=task_row.node_ref,
        status=task_row.status,
        started_at=task_row.started_at,
        completed_at=task_row.completed_at,
        ingestion_run_id=task_row.ingestion_run_id,
        indicator_result_set_id=task_row.indicator_result_set_id,
        emitted_at=_now(),
    )


def publish_task_transition(bus: Any | None, task_row: Any) -> None:
    """Publish a task's current state as a ``TaskStatusEvent`` (no-op if ``bus``
    is ``None``). The single publish point for a task transition, shared by
    the in-process orchestrator and the ``worker_runner`` IPC replay so the two
    can never drift on the event shape."""
    if bus is not None:
        bus.publish(make_task_status_event(task_row))


def publish_run_status(
    bus: EventPublisher | None, run_id: RunId, status: RunStatus
) -> None:
    """Publish a run's status as a ``RunStatusEvent`` (no-op if ``bus`` is
    ``None``). Shared by the orchestrator + ``worker_runner``."""
    if bus is not None:
        bus.publish(make_run_status_event(run_id, status))


if TYPE_CHECKING:  # pragma: no cover - conformance is checked, never executed
    _publisher: EventPublisher = OrchestrationEventBus()
    _cancellation: CancellationSignal = OrchestrationEventBus()
    _orchestrator_bus: OrchestratorBus = OrchestrationEventBus()
