"""``/api/v1/runs`` and ``/api/v1/projects/{id}/runs`` endpoints.

Per ``17_API_DESIGN.md`` + ``12_ORCHESTRATION.md`` "API surface":

- ``GET /api/v1/runs/{run_id}`` — Run state + aggregated task counts.
- ``GET /api/v1/runs/{run_id}/tasks`` — Page[Task] for one run.
- ``GET /api/v1/runs/{run_id}/events`` — SSE event stream.
- ``POST /api/v1/runs/{run_id}/cancel`` — request cooperative cancel.
- ``GET /api/v1/projects/{id}/runs`` — Page[Run] history, newest-first.

Slice 3 adds SSE + cancellation; resume drills land in slice 4.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from ghsci.api.pagination import PageEnvelope
from ghsci.orchestration.events import (
    OrchestrationEventBus,
    make_run_status_event,
    make_task_status_event,
)
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId, RunId, TaskId
from ghsci.storage.interfaces.run import RunStatus
from ghsci.storage.interfaces.task import TaskStatus

_TERMINAL_RUN_STATUSES = frozenset(
    {"succeeded", "partial_success", "failed", "cancelled"}
)
_HEARTBEAT_S = 15.0
"""How often to emit a ``: heartbeat\\n\\n`` SSE comment when no
event has fired. Browsers + reverse proxies typically time out
idle SSE streams around 30-60s; 15s is well inside that envelope."""

runs_router = APIRouter(prefix="/api/v1/runs", tags=["runs"])
project_runs_router = APIRouter(prefix="/api/v1/projects", tags=["runs"])


class TaskCounts(BaseModel):
    """Per ``12_ORCHESTRATION.md`` Run schema — aggregated for fast UI."""

    model_config = ConfigDict(extra="forbid")

    total: int
    pending: int = 0
    ready: int = 0
    running: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0
    cancelled: int = 0


class RunResponse(BaseModel):
    """``GET /runs/{id}`` response shape (subset of the architecture's
    full ``Run`` model — full intent + trace_id land in slice 3)."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    project_id: UUID
    config_snapshot_id: UUID
    scenario_id: UUID | None
    kind: str
    status: RunStatus
    task_counts: TaskCounts
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    created_at: datetime
    created_by: str
    code_version: str
    trace_context: str | None
    error: str | None


class TaskResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    run_id: UUID
    kind: str
    node_ref: str
    status: TaskStatus
    depends_on_task_ids: list[UUID]
    ingestion_run_id: UUID | None
    indicator_result_set_id: UUID | None
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    attempt: int
    created_at: datetime
    error: str | None


def _backend(request: Request) -> Any:
    return request.app.state.backend


def _event_bus(request: Request) -> OrchestrationEventBus:
    bus: OrchestrationEventBus = request.app.state.event_bus
    return bus


def _duration_ms(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None:
        return None
    delta = end - start
    return int(delta.total_seconds() * 1000)


def _aggregate_task_counts(tasks: list[Any]) -> TaskCounts:
    counter: Counter[str] = Counter(t.status for t in tasks)
    return TaskCounts(
        total=len(tasks),
        pending=counter.get("pending", 0),
        ready=counter.get("ready", 0),
        running=counter.get("running", 0),
        succeeded=counter.get("succeeded", 0),
        failed=counter.get("failed", 0),
        skipped=counter.get("skipped", 0),
        cancelled=counter.get("cancelled", 0),
    )


def _to_run_response(run: Any, tasks: list[Any]) -> RunResponse:
    return RunResponse(
        id=run.id,
        project_id=run.project_id,
        config_snapshot_id=run.config_snapshot_id,
        scenario_id=run.scenario_id,
        kind=run.kind,
        status=run.status,
        task_counts=_aggregate_task_counts(tasks),
        started_at=run.started_at,
        completed_at=run.completed_at,
        duration_ms=_duration_ms(run.started_at, run.completed_at),
        created_at=run.created_at,
        created_by=run.created_by,
        code_version=run.code_version,
        trace_context=run.trace_context,
        error=run.error,
    )


def _to_task_response(task: Any) -> TaskResponse:
    return TaskResponse(
        id=task.id,
        run_id=task.run_id,
        kind=task.kind,
        node_ref=task.node_ref,
        status=task.status,
        depends_on_task_ids=list(task.depends_on_task_ids),
        ingestion_run_id=task.ingestion_run_id,
        indicator_result_set_id=task.indicator_result_set_id,
        started_at=task.started_at,
        completed_at=task.completed_at,
        duration_ms=_duration_ms(task.started_at, task.completed_at),
        attempt=task.attempt,
        created_at=task.created_at,
        error=task.error,
    )


@runs_router.get("/{run_id}", status_code=status.HTTP_200_OK)
def get_run(run_id: UUID, request: Request) -> RunResponse:
    backend = _backend(request)
    run = backend.run.get(RunId(run_id))
    tasks = backend.task.list_for_run(run.id)
    return _to_run_response(run, tasks)


@runs_router.get("/{run_id}/tasks", status_code=status.HTTP_200_OK)
def list_tasks(
    run_id: UUID,
    request: Request,
    limit: int = Query(default=100, ge=1, le=500),
) -> PageEnvelope[TaskResponse]:
    backend = _backend(request)
    # Touch the run row first so a missing run produces 404, not an
    # empty page (which is harder to debug).
    backend.run.get(RunId(run_id))
    tasks = backend.task.list_for_run(RunId(run_id))
    items = [_to_task_response(t) for t in tasks[:limit]]
    return PageEnvelope[TaskResponse](items=items, next_page_token=None)


@runs_router.get("/{run_id}/tasks/{task_id}", status_code=status.HTTP_200_OK)
def get_task(run_id: UUID, task_id: UUID, request: Request) -> TaskResponse:
    backend = _backend(request)
    backend.run.get(RunId(run_id))  # 404 mapping for unknown run
    task = backend.task.get(TaskId(task_id))
    if task.run_id != RunId(run_id):
        raise NotFoundError(f"task {task_id} not found in run {run_id}")
    return _to_task_response(task)


def _sse_format(event_name: str, payload: dict[str, Any]) -> str:
    """Format one SSE record per the wire spec: ``event:`` line +
    ``data:`` line + blank line. ``payload`` is JSON-encoded inline."""
    return f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"


@runs_router.get("/{run_id}/events")
async def stream_events(run_id: UUID, request: Request) -> StreamingResponse:
    """SSE event stream per ``12_ORCHESTRATION.md`` "SSE event stream".

    Behavior:
    - Snapshot the current run + task state immediately so a late
      subscriber learns the latest status without waiting for the
      next transition.
    - Subscribe to the in-process event bus and forward each event
      verbatim until the run reaches a terminal status (then close
      the stream cleanly).
    - Emit ``: heartbeat`` SSE comments when idle so the connection
      stays alive across reverse proxies.

    Receiver-must-be-idempotent: ``subscribe()`` is called *before*
    the snapshot read, so an event that fires between the two will
    be both reflected in the snapshot AND replayed from the queue.
    Each task_status event carries the full row, so a duplicate
    update is a no-op for any reasonable consumer (UI rerender,
    log line, etc.).

    Client-disconnect detection lags by up to ``_HEARTBEAT_S`` (one
    heartbeat-tick) because the queue read blocks in a thread
    pool. Acceptable: the queue + subscriber dict are freed within
    that window via the ``finally`` arm.

    Single-process v1: the bus is in-memory. Multi-worker uvicorn
    (or v2 multi-process) would need Redis pub/sub or DB
    LISTEN/NOTIFY. Documented in ``orchestration/events.py``.
    """
    backend = _backend(request)
    bus = _event_bus(request)
    rid = RunId(run_id)
    # Validate the run exists before we open a stream — 404 stays a
    # clean problem+json, doesn't get wrapped in SSE noise.
    backend.run.get(rid)

    loop = asyncio.get_running_loop()
    sq = bus.subscribe(rid, loop)

    async def gen() -> AsyncIterator[bytes]:
        try:
            run = backend.run.get(rid)
            tasks = backend.task.list_for_run(rid)
            yield _sse_format(
                "run_status",
                make_run_status_event(rid, run.status).model_dump(mode="json"),
            ).encode("utf-8")
            for t in tasks:
                yield _sse_format(
                    "task_status",
                    make_task_status_event(t).model_dump(mode="json"),
                ).encode("utf-8")
            if run.status in _TERMINAL_RUN_STATUSES:
                return

            while True:
                if await request.is_disconnected():
                    return
                # Native asyncio await — does NOT block an executor
                # thread. Codex M6 review #4 caught the prior impl
                # parking on ``run_in_executor(sq.get, ...)`` which
                # competed with orchestrator dispatch for the
                # default thread pool.
                try:
                    payload = await asyncio.wait_for(sq.get(), timeout=_HEARTBEAT_S)
                except TimeoutError:
                    yield b": heartbeat\n\n"
                    continue
                event_name = payload.get("event", "task_status")
                yield _sse_format(event_name, payload).encode("utf-8")
                if (
                    event_name == "run_status"
                    and payload.get("status") in _TERMINAL_RUN_STATUSES
                ):
                    return
        finally:
            bus.unsubscribe(rid, sq)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",  # nginx hint
        },
    )


class CancelResponse(BaseModel):
    """``POST /runs/{id}/cancel`` 202 body."""

    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    status: Literal["cancellation_requested", "already_terminal"]


@runs_router.post("/{run_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
def cancel_run(run_id: UUID, request: Request) -> CancelResponse:
    """Request cooperative cancellation of a run. Returns 202 if
    the run exists; the orchestrator polls the cancellation flag
    between tasks and transitions remaining ones to ``cancelled``
    + the run row to ``cancelled``.

    Already-terminal runs short-circuit with
    ``status: "already_terminal"`` and the cancellation flag is
    NOT set — the orchestrator that would have observed it is
    long gone, and setting the flag would leak a ``threading.Event``
    in the bus's per-run dict (no consumer to call
    ``clear_cancellation``)."""
    backend = _backend(request)
    bus = _event_bus(request)
    rid = RunId(run_id)
    run = backend.run.get(rid)  # 404 mapping for unknown run
    if run.status in _TERMINAL_RUN_STATUSES:
        return CancelResponse(run_id=run_id, status="already_terminal")
    # Subprocess apply: SIGTERM the worker, whose handler flips the cancel flag
    # its orchestrator polls between tasks. In-process apply: set the bus flag
    # the in-process orchestrator polls. (Harmless to do both.)
    handle = getattr(request.app.state, "workers", {}).get(rid)
    if handle is not None:
        handle.terminate()
    bus.request_cancel(rid)
    return CancelResponse(run_id=run_id, status="cancellation_requested")


@project_runs_router.get("/{project_id}/runs", status_code=status.HTTP_200_OK)
def list_project_runs(
    project_id: UUID,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> PageEnvelope[RunResponse]:
    """N+1 note: each row in the page calls ``list_for_run`` to
    aggregate task counts. Acceptable at v1's scale (≤200 runs,
    ≤30 tasks per run = ≤6k row reads); when run history grows,
    ``TaskRepository`` should expose a ``count_for_run_by_status``
    aggregator that uses GROUP BY on the DB side."""
    backend = _backend(request)
    pid = ProjectId(project_id)
    # 404 guard (Codex M6 review #5): without this, an unknown
    # project_id silently returns 200 with an empty page —
    # masking typos and weakening the project boundary semantics.
    # Same pattern as compare endpoint.
    backend.project_config.get_project(pid)
    runs = backend.run.list_for_project(pid, limit=limit)
    items = [_to_run_response(r, backend.task.list_for_run(r.id)) for r in runs]
    return PageEnvelope[RunResponse](items=items, next_page_token=None)
