"""Tier 1 — apply-worker IPC protocol + worker-side adapters.

Covers the wire schema (`worker_ipc`) and the fakes (`worker_adapters`) the
worker subprocess uses to run the unchanged Orchestrator without a global DB.
No subprocess, no DB.
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from ghsci.orchestration import worker_ipc
from ghsci.orchestration.events import make_run_status_event, make_task_status_event
from ghsci.orchestration.worker_adapters import (
    WorkerEventBus,
    WorkerGlobalBackend,
    stream_emitter,
)
from ghsci.orchestration.worker_ipc import (
    Heartbeat,
    LogEvent,
    RunComplete,
    RunRunning,
    TaskComplete,
    TaskReady,
    TaskRunning,
    TasksPlanned,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    IngestionRunId,
    ProjectId,
    RunId,
    TaskId,
)
from ghsci.storage.interfaces.run import RunRow
from ghsci.storage.interfaces.task import TaskWrite

pytestmark = pytest.mark.unit


def _now() -> datetime:
    return datetime(2026, 6, 6, 12, 0, 0, tzinfo=UTC)


def _run_row(run_id: RunId) -> RunRow:
    return RunRow(
        id=run_id,
        project_id=ProjectId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        kind="apply",
        status="pending",
        created_by="api",
        code_version="test",
        created_at=_now(),
    )


def _task_writes(run_id: RunId, n: int = 2) -> list[TaskWrite]:
    return [
        TaskWrite(
            id=TaskId(uuid4()),
            run_id=run_id,
            kind="loader_step",
            node_ref=f"prov.role{i}.keys",
            status="pending",
        )
        for i in range(n)
    ]


# --- wire schema round-trip --------------------------------------------------


@pytest.mark.unit
def test_each_event_round_trips() -> None:
    run_id = RunId(uuid4())
    tid = TaskId(uuid4())
    events: list[worker_ipc.WorkerEvent] = [
        TasksPlanned(tasks=_task_writes(run_id)),
        RunRunning(run_id=run_id, started_at=_now()),
        TaskReady(task_id=tid),
        TaskRunning(task_id=tid, started_at=_now()),
        TaskComplete(
            task_id=tid,
            status="succeeded",
            completed_at=_now(),
            ingestion_run_id=IngestionRunId(uuid4()),
        ),
        RunComplete(run_id=run_id, status="succeeded", completed_at=_now()),
        LogEvent(message="hello", pid=4242),
        Heartbeat(ts=_now()),
    ]
    for ev in events:
        parsed = worker_ipc.parse_line(ev.model_dump_json())
        assert parsed == ev
        assert parsed.type == ev.type


@pytest.mark.unit
def test_parse_rejects_unknown_type_and_extra_fields() -> None:
    with pytest.raises(Exception):  # noqa: B017 - pydantic ValidationError
        worker_ipc.parse_line('{"type": "nope"}')
    with pytest.raises(Exception):  # noqa: B017
        worker_ipc.parse_line(
            '{"type": "heartbeat", "ts": "2026-06-06T12:00:00Z", "extra": 1}'
        )


@pytest.mark.unit
def test_emit_and_read_events_stream_round_trip() -> None:
    buf = io.StringIO()
    out = [
        RunRunning(run_id=RunId(uuid4()), started_at=_now()),
        Heartbeat(ts=_now()),
    ]
    for ev in out:
        worker_ipc.emit(buf, ev)
    buf.seek(0)
    got = list(worker_ipc.read_events(buf))
    assert got == out


# --- worker-side adapters ----------------------------------------------------


@pytest.mark.unit
def test_global_backend_emits_and_returns_rows() -> None:
    captured: list[worker_ipc.WorkerEvent] = []
    run_id = RunId(uuid4())
    g = WorkerGlobalBackend(run_row=_run_row(run_id), emit=captured.append)

    writes = _task_writes(run_id, n=2)
    rows = g.task.bulk_insert_tasks(writes)
    assert [r.id for r in rows] == [w.id for w in writes]
    assert isinstance(captured[-1], TasksPlanned)

    running = g.run.mark_run_running(run_id, started_at=_now())
    assert running.status == "running" and running.started_at == _now()
    assert isinstance(captured[-1], RunRunning)

    tid = writes[0].id
    g.task.transition_ready([tid])
    assert g.task.get(tid).status == "ready"
    assert isinstance(captured[-1], TaskReady)

    mr = g.task.mark_task_running(tid, started_at=_now())
    assert mr.status == "running"
    assert isinstance(captured[-1], TaskRunning)
    # The orchestrator builds an SSE event from the returned row — must not raise.
    assert make_task_status_event(mr).task_id == tid

    irid = IngestionRunId(uuid4())
    done = g.task.complete_task(
        tid, status="succeeded", completed_at=_now(), ingestion_run_id=irid
    )
    assert done.status == "succeeded"
    assert done.ingestion_run_id == irid
    assert make_task_status_event(done).ingestion_run_id == irid
    tc = captured[-1]
    assert isinstance(tc, TaskComplete)
    assert tc.status == "succeeded" and tc.ingestion_run_id == irid

    final = g.run.complete_run(run_id, status="succeeded", completed_at=_now())
    assert final.status == "succeeded"
    assert make_run_status_event(final.id, final.status).status == "succeeded"
    assert isinstance(captured[-1], RunComplete)


@pytest.mark.unit
def test_stream_emitter_writes_jsonl() -> None:
    buf = io.StringIO()
    run_id = RunId(uuid4())
    g = WorkerGlobalBackend(run_row=_run_row(run_id), emit=stream_emitter(buf))
    g.run.mark_run_running(run_id, started_at=_now())
    buf.seek(0)
    [ev] = list(worker_ipc.read_events(buf))
    assert isinstance(ev, RunRunning) and ev.run_id == run_id


@pytest.mark.unit
def test_event_bus_cancellation_flag_and_noop_publish() -> None:
    bus = WorkerEventBus()
    run_id = RunId(uuid4())
    assert bus.is_cancelled(run_id) is False
    bus.publish(object())  # no-op, must not raise
    bus.request_cancel(run_id)
    assert bus.is_cancelled(run_id) is True
    bus.clear_cancellation(run_id)  # no-op for the worker; flag stays set
    assert bus.is_cancelled(run_id) is True
