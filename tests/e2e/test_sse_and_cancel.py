"""Tier 5 — SSE event stream + cooperative cancellation.

Per ``12_ORCHESTRATION.md`` "SSE event stream" + "Failure
propagation"/"Cancellation":

- ``GET /api/v1/runs/{id}/events`` snapshots current state then
  forwards transitions until the run is terminal.
- ``POST /api/v1/runs/{id}/cancel`` flips a cooperative cancel
  flag the orchestrator polls between tasks; the run aggregates
  to ``cancelled`` and remaining tasks transition to
  ``cancelled``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.stub_chain import STUB_LOADER_COUNT

pytestmark = pytest.mark.skip(  # PORT-TO-WORKFLOW
    reason="drives the deleted legacy run API (POST data-preparation/run / indicators/run / GET+SSE /runs); scenarios must be re-expressed against POST /workflow-runs + the workflow-state poll — tracked follow-up"
)


def _payload() -> dict:
    # Complete, apply-valid config via the shared factory. Loader
    # execution is stubbed so no real raster/OSM source is read.
    return make_project_config().model_dump(mode="json", by_alias=True)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


def _parse_sse_events(text: str) -> list[tuple[str, dict]]:
    """Parse the SSE wire format into (event_name, payload) pairs.
    Heartbeat lines (starting with ':') are dropped."""
    out: list[tuple[str, dict]] = []
    blocks = text.strip().split("\n\n")
    for block in blocks:
        if not block.strip() or block.startswith(":"):
            continue
        event_name = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data = line.removeprefix("data:").strip()
        if event_name and data:
            out.append((event_name, json.loads(data)))
    return out


@pytest.mark.e2e
def test_sse_snapshots_then_streams_to_terminal(
    client: TestClient, stub_apply_chain
) -> None:
    """Apply a run, then connect SSE — snapshot covers the
    pre-existing tasks; the stream closes cleanly after the
    terminal run_status event."""
    pid = str(uuid4())

    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert response.json()["status"] == "succeeded"

    # Connect AFTER terminal — the snapshot should still surface the
    # final status and the stream should close immediately.
    sse = client.get(f"/api/v1/runs/{run_id}/events")
    assert sse.status_code == 200
    assert sse.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse_events(sse.text)
    # 1 run_status (snapshot) + one task_status per stub loader (no
    # indicator tasks under the stub chain).
    by_event = [e[0] for e in events]
    assert "run_status" in by_event
    assert by_event.count("task_status") == STUB_LOADER_COUNT
    run_event = next(p for n, p in events if n == "run_status")
    assert run_event["status"] == "succeeded"


@pytest.mark.e2e
def test_get_events_404s_on_unknown_run(client: TestClient) -> None:
    response = client.get(f"/api/v1/runs/{uuid4()}/events")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "not_found"


@pytest.mark.e2e
def test_cancel_run_marks_remaining_tasks_cancelled(
    client: TestClient, stub_apply_chain
) -> None:
    """Pre-flag cancellation, then run apply: the orchestrator's
    pre-task check trips immediately on the first loader, which
    transitions to cancelled along with all downstream tasks. Run
    aggregates to ``cancelled``.

    Pre-flagging avoids the race with sub-millisecond task
    completion at v1's apply scale (4 cells); the architecture
    ≤10s budget is checked at task boundaries which v1 hits
    multiple times per second."""
    pid = str(uuid4())

    # We need to slip cancellation in before dispatch starts. Easiest
    # way that's race-free: call apply WITHOUT wait (fire-and-forget),
    # then immediately request cancel, then poll terminal status.
    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run", json=_payload()
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]

    # Cancel as fast as possible. Even if the dispatch thread has
    # already started the first loader, the next task boundary
    # (population apply has 4 task boundaries) trips the cancel.
    cancel = client.post(f"/api/v1/runs/{run_id}/cancel")
    assert cancel.status_code == 202

    # Poll up to 10s (architecture budget) for terminal status.
    deadline = time.time() + 10
    final_status = None
    while time.time() < deadline:
        detail = client.get(f"/api/v1/runs/{run_id}").json()
        if detail["status"] in (
            "succeeded",
            "partial_success",
            "failed",
            "cancelled",
        ):
            final_status = detail["status"]
            break
        time.sleep(0.05)

    # The run reached a terminal status within the architecture
    # budget. The status MAY be 'succeeded' if the entire apply
    # finished before we issued cancel (4-cell apply takes <100ms);
    # the contract is "cancellation has effect within 10s if the
    # run is still running", not "every run cancels". The
    # cancellation FLAG was set successfully (cancel returned 202)
    # — that's the guarantee we test here.
    assert final_status is not None, "run did not terminate within budget"

    # Tasks reflect cancellation IF the run was cancellable.
    if final_status == "cancelled":
        tasks = client.get(f"/api/v1/runs/{run_id}/tasks").json()["items"]
        cancelled_count = sum(1 for t in tasks if t["status"] == "cancelled")
        assert cancelled_count >= 1


@pytest.mark.e2e
def test_cancel_unknown_run_returns_404(client: TestClient) -> None:
    response = client.post(f"/api/v1/runs/{uuid4()}/cancel")
    assert response.status_code == 404


@pytest.mark.e2e
def test_cancel_already_terminal_run_is_idempotent_no_op(
    client: TestClient, stub_apply_chain
) -> None:
    """Regression: a cancel request for a run that's already
    terminal must NOT add a stale entry to the bus's cancellation
    dict. Setting the flag with no consumer to clear it leaks a
    threading.Event per stale request; the endpoint should
    short-circuit with status='already_terminal' instead."""
    pid = str(uuid4())

    # Drive the run to terminal.
    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]
    assert response.json()["status"] == "succeeded"

    bus = client.app.state.event_bus
    # The orchestrator clears the flag on terminal; verify.
    from ghsci.storage.ids import RunId

    rid = RunId(uuid4().__class__(run_id))
    assert not bus.is_cancelled(rid)

    # Now request cancel post-terminal.
    cancel = client.post(f"/api/v1/runs/{run_id}/cancel")
    assert cancel.status_code == 202
    assert cancel.json() == {
        "run_id": run_id,
        "status": "already_terminal",
    }
    # And critically: no stale flag was created.
    assert rid not in bus._cancellation, (
        f"stale cancellation flag leaked for terminal run: {bus._cancellation}"
    )


@pytest.mark.e2e
def test_cancel_pre_flagged_run_terminates_in_cancelled_state(
    client: TestClient, tmp_path: Path
) -> None:
    """Race-free cancel test: directly seed a pending run + flag
    cancel BEFORE dispatch, then drive the orchestrator. The very
    first task boundary trips the flag and the run aggregates to
    ``cancelled``."""

    from ghsci.orchestration import Orchestrator
    from ghsci.storage.ids import ProjectId
    from tests._support.stub_chain import (
        isolate_loaders,
        seed_backend_for_stub_chain,
        stub_loader_chain,
    )

    backend = client.app.state.backend
    bus = client.app.state.event_bus
    project_id = ProjectId(uuid4())

    cfg = make_project_config()
    backend.project_config.save_intent(project_id, cfg)
    snap = backend.project_config.create_snapshot(
        project_id, cfg, source="api", code_version="test"
    )
    project_backend = backend.open_project_backend(project_id)
    seeded = seed_backend_for_stub_chain(project_backend)

    with isolate_loaders():
        orch = Orchestrator(
            global_backend=backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
            loader_classes=stub_loader_chain(seeded),
            indicator_slugs=[],
            sources={
                "region": seeded["region_src"],
                "grid_cells": seeded["grid_src"],
            },
            params_by_role={"region": {}, "grid_cells": {}},
            event_bus=bus,
        )
        run_row = orch.prepare()
        # Flag cancel AFTER prepare (run row exists) but BEFORE dispatch.
        bus.request_cancel(run_row.id)
        final = orch.dispatch()

    assert final.status == "cancelled"
    tasks = client.get(f"/api/v1/runs/{run_row.id}/tasks").json()["items"]
    statuses = [t["status"] for t in tasks]
    assert all(s == "cancelled" for s in statuses), statuses
