"""In-process event bus for the orchestrator.

Per ``12_ORCHESTRATION.md`` "SSE event stream" + "Failure
propagation"/"Cancellation":

- The orchestrator publishes typed events as run/task transitions
  happen.
- The SSE endpoint subscribes per ``run_id`` and forwards events
  (plus heartbeats) to the HTTP client.
- ``POST /runs/{id}/cancel`` flips a per-run cancellation flag
  the orchestrator polls between tasks.

v1 is single-process (per ``02_DATABASE_ARCHITECTURE.md`` "single-
tenant single-machine"), so an in-memory pub/sub plus a
thread-safe cancellation flag are sufficient. Multi-worker uvicorn
or v2 multi-process needs a Redis pub/sub (or DB LISTEN/NOTIFY
when we move to PostgreSQL).

Thread-safety: events are published from the dispatch thread via
``loop.run_in_executor``; subscribers read from the asyncio event
loop. ``queue.SimpleQueue`` is thread-safe and avoids the
asyncio.Queue cross-thread footgun.
"""

from __future__ import annotations

import queue
import threading
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    IndicatorResultSetId,
    IngestionRunId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.run import RunStatus
from ghsci.storage.interfaces.task import TaskKind, TaskStatus

EventName = Literal["run_status", "task_status", "expectation_summary"]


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


class CancellationRequested(Exception):
    """Raised inside the orchestrator's dispatch loop when the
    run's cancellation flag is set. The orchestrator catches this,
    marks remaining tasks ``cancelled``, and aggregates the run
    to ``cancelled`` status."""


class OrchestrationEventBus:
    """Process-singleton pub/sub keyed by ``run_id`` + per-run
    cancellation flags.

    One instance lives on ``app.state.event_bus`` (production) or
    is constructed per-test (test harness). The Orchestrator takes
    it as a constructor argument and uses it to publish + check
    cancellation; the API endpoints subscribe + request cancel.
    """

    def __init__(self) -> None:
        self._subs: dict[RunId, list[queue.SimpleQueue[Any]]] = {}
        self._cancellation: dict[RunId, threading.Event] = {}
        self._lock = threading.Lock()

    def subscribe(self, run_id: RunId) -> queue.SimpleQueue[Any]:
        """Return a fresh per-subscriber queue. Caller must
        ``unsubscribe`` to free the slot when their stream ends."""
        sq: queue.SimpleQueue[Any] = queue.SimpleQueue()
        with self._lock:
            self._subs.setdefault(run_id, []).append(sq)
        return sq

    def unsubscribe(self, run_id: RunId, sq: queue.SimpleQueue[Any]) -> None:
        with self._lock:
            subs = self._subs.get(run_id)
            if subs and sq in subs:
                subs.remove(sq)
            if subs is not None and not subs:
                self._subs.pop(run_id, None)

    def publish(self, event: OrchestrationEvent) -> None:
        with self._lock:
            subs = list(self._subs.get(event.run_id, ()))
        # Drop the lock before fanout so a slow consumer can't
        # block other publishers.
        payload = event.model_dump(mode="json")
        for sq in subs:
            sq.put(payload)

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
