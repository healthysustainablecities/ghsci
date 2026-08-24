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

import asyncio
import logging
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

_log = logging.getLogger("ghsci.orchestration.events")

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


class _Subscriber:
    """One SSE consumer's queue + the asyncio loop it runs on.

    ``publish`` is called from the dispatch THREAD (via
    ``run_in_executor``); the queue is drained by an ASYNC handler.
    Bridging across the thread boundary uses
    ``loop.call_soon_threadsafe`` to schedule a ``put_nowait`` on
    the queue's owning loop — never blocks a thread, never hands
    cross-thread access to ``asyncio.Queue`` directly (which would
    be unsafe). Codex M6 review #4 caught the prior implementation
    blocking dispatch threads on idle SSE clients."""

    __slots__ = ("loop", "queue")

    # Bound the per-subscriber queue: ``publish`` never blocks (it
    # ``put_nowait``s), so without a cap a stalled SSE consumer would grow
    # this queue without limit across a long run. A consumer this far behind
    # is effectively dead; the bus drops further events for it (with a
    # warning) rather than leaking memory.
    _MAXSIZE = 256

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self.queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=self._MAXSIZE)


class EventPublisher(Protocol):
    """Emits orchestration events. P0 seam 4 of ADR 0007 (v2 README §11.E)."""

    def publish(self, event: OrchestrationEvent) -> None: ...


class EventSubscriptions(Protocol):
    """Hands out per-subscriber, loop-bound queues to tail a run's events.

    Separate from :class:`EventPublisher` because publishing and subscribing are
    not the same capability and are not always both available. The worker
    publishes and never subscribes; a hosted edition's API replica subscribes to a
    stream it does not itself write.
    """

    def subscribe(
        self, run_id: RunId, loop: asyncio.AbstractEventLoop
    ) -> asyncio.Queue[Any]: ...

    def unsubscribe(self, run_id: RunId, sq: asyncio.Queue[Any]) -> None: ...


class CancellationSignal(Protocol):
    """Whether a run has been asked to stop.

    Split out from the event bus because it is not an event at all — it is
    interrogable state that the orchestrator polls between tasks. In this process
    it happens to be a flag on the same object that does pub/sub; in the worker it
    is a local flag set by a SIGTERM handler; in a hosted edition it becomes a read
    of ``runs.cancel_requested``. Three different mechanisms, one question.
    """

    def request_cancel(self, run_id: RunId) -> None: ...

    def is_cancelled(self, run_id: RunId) -> bool: ...

    def clear_cancellation(self, run_id: RunId) -> None: ...


class OrchestratorBus(EventPublisher, CancellationSignal, Protocol):
    """What the orchestrator and the run finaliser actually need: publish, and ask
    whether to stop. Notably NOT subscription — nothing on the execution side ever
    subscribes, and typing it here is what let a worker-side stand-in be passed
    under a ``# type: ignore`` for as long as it has been."""


class OrchestrationEventBus:
    """Process-singleton pub/sub keyed by ``run_id`` + per-run
    cancellation flags.

    One instance lives on ``app.state.event_bus`` (production) or
    is constructed per-test (test harness). The Orchestrator takes
    it as a constructor argument and uses it to publish + check
    cancellation; the API endpoints subscribe + request cancel.

    Cross-thread bridging (M6 slice 5.x): publishers run from
    the orchestrator's dispatch thread, subscribers from the
    asyncio event loop serving SSE. Each subscriber records its
    owning loop so ``publish`` can use
    ``loop.call_soon_threadsafe`` to schedule a non-blocking
    ``put_nowait`` instead of having SSE handlers block executor
    threads on ``queue.get()`` (which competes with dispatch for
    the default thread pool).
    """

    def __init__(self) -> None:
        self._subs: dict[RunId, list[_Subscriber]] = {}
        self._cancellation: dict[RunId, threading.Event] = {}
        self._lock = threading.Lock()

    def subscribe(
        self, run_id: RunId, loop: asyncio.AbstractEventLoop
    ) -> asyncio.Queue[Any]:
        """Return an asyncio.Queue this subscriber will await events
        on. ``loop`` is the event loop the queue will be drained on
        — the caller passes ``asyncio.get_running_loop()``. Caller
        must ``unsubscribe`` to free the slot when their stream
        ends; the queue's bare existence keeps it alive in our
        ``_subs`` dict."""
        sub = _Subscriber(loop)
        with self._lock:
            self._subs.setdefault(run_id, []).append(sub)
        return sub.queue

    def unsubscribe(self, run_id: RunId, sq: asyncio.Queue[Any]) -> None:
        with self._lock:
            subs = self._subs.get(run_id)
            if subs is not None:
                self._subs[run_id] = [s for s in subs if s.queue is not sq]
                if not self._subs[run_id]:
                    self._subs.pop(run_id, None)

    @staticmethod
    def _safe_put(queue: asyncio.Queue[Any], item: Any, run_id: RunId) -> None:
        """Runs on the subscriber's loop. Drops the event (with a warning)
        when the bounded queue is full rather than raising into the loop."""
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            _log.warning(
                "SSE subscriber queue full for run %s; dropping event "
                "(consumer too slow / stalled)",
                run_id,
            )

    def publish(self, event: OrchestrationEvent) -> None:
        with self._lock:
            subs = list(self._subs.get(event.run_id, ()))
        # Drop the lock before fanout so a slow consumer can't
        # block other publishers. ``call_soon_threadsafe`` is the
        # canonical thread → loop bridge; if a loop is closed
        # (subscriber disconnected mid-publish), ``RuntimeError`` is
        # raised — we drop that dead subscriber proactively rather than
        # leaking it until the next ``unsubscribe``.
        payload = event.model_dump(mode="json")
        dead: list[_Subscriber] = []
        for sub in subs:
            try:
                sub.loop.call_soon_threadsafe(
                    self._safe_put, sub.queue, payload, event.run_id
                )
            except RuntimeError:
                _log.debug(
                    "subscriber loop is closed; dropping subscriber for run %s",
                    event.run_id,
                )
                dead.append(sub)
        if dead:
            with self._lock:
                current = self._subs.get(event.run_id)
                if current is not None:
                    self._subs[event.run_id] = [s for s in current if s not in dead]
                    if not self._subs[event.run_id]:
                        self._subs.pop(event.run_id, None)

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
    is ``None``). The single SSE-publish point for a task transition, shared by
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
    _subscriptions: EventSubscriptions = OrchestrationEventBus()
    _cancellation: CancellationSignal = OrchestrationEventBus()
    _orchestrator_bus: OrchestratorBus = OrchestrationEventBus()
