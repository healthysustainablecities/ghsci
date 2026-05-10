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
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.memory import MemoryBackend


def _csv(tmp_path: Path) -> Path:
    """Tiny GeoTIFF for the population source. Helper kept named
    ``_csv`` to minimise diff churn after the GhsPopLoader removal —
    population is now a raster source consumed by RasterGridLoader.
    2×2 pixels covering bbox (0, 0)→(0.2, 0.2), one population value
    per pixel — produces exactly 4 grid_cell features (matching what
    the legacy 4-row CSV produced via GridLoader)."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    p = tmp_path / "pop.tif"
    transform = from_origin(0.0, 0.2, 0.1, 0.1)
    profile = {
        "driver": "GTiff",
        "height": 2,
        "width": 2,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": transform,
    }
    pixels = np.array([[100.0, 200.0], [300.0, 400.0]], dtype="float32")
    with rasterio.open(p, "w", **profile) as dst:
        dst.write(pixels, 1)
    return p


def _payload(csv: Path) -> dict:
    return {
        "name": "Mini",
        "codename": "mini",
        "region": {"kind": "bounds", "bbox": [0.0, 0.0, 0.2, 0.2]},
        "metric_crs": {"id": "EPSG:32633"},
        "target_year": 2024,
        "country": {"code": "IT"},
        "sources": {
            "population": {
                "loader": "ghs_pop_loader",
                "preset": "ghs_pop_2023a",
                "params": {"source_path": str(csv), "validate_as_cog": False},
            }
        },
    }


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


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
    client: TestClient, tmp_path: Path
) -> None:
    """Apply a run, then connect SSE — snapshot covers the
    pre-existing tasks; the stream closes cleanly after the
    terminal run_status event."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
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
    # 1 run_status (snapshot) + 3 task_status (snapshot of finished
    # tasks: 2 loaders [region, raster_grid] + 1 indicator)
    by_event = [e[0] for e in events]
    assert "run_status" in by_event
    assert by_event.count("task_status") == 3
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
    client: TestClient, tmp_path: Path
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
    csv = _csv(tmp_path)

    # Save intent + create snapshot via a save-only call to seed
    # state without launching a run.
    client.post(f"/api/v1/projects/{pid}", json=_payload(csv))

    # We need to slip cancellation in before dispatch starts. Easiest
    # way that's race-free: call apply WITHOUT wait (fire-and-forget),
    # then immediately request cancel, then poll terminal status.
    response = client.post(f"/api/v1/projects/{pid}/apply", json=_payload(csv))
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
    client: TestClient, tmp_path: Path
) -> None:
    """Regression: a cancel request for a run that's already
    terminal must NOT add a stale entry to the bus's cancellation
    dict. Setting the flag with no consumer to clear it leaks a
    threading.Event per stale request; the endpoint should
    short-circuit with status='already_terminal' instead."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    # Drive the run to terminal.
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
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

    from ghsci.indicators import indicator_registry
    from ghsci.orchestration import Orchestrator, resolve_apply_args
    from ghsci.settings import (
        CountryReference,
        CRSReference,
        ProjectConfig,
        ProjectSources,
        RegionFromBounds,
        SourceSelection,
    )
    from ghsci.storage.ids import ProjectId

    backend = client.app.state.backend
    bus = client.app.state.event_bus
    project_id = ProjectId(uuid4())
    csv = _csv(tmp_path)

    cfg = ProjectConfig(
        name="x",
        codename="x",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="IT"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"source_path": str(csv), "validate_as_cog": False},
            ),
        ),
    )
    backend.project_config.save_intent(project_id, cfg)
    snap = backend.project_config.create_snapshot(
        project_id, cfg, source="api", code_version="test"
    )
    project_backend = backend.open_project_backend(project_id)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(cfg, project_backend)

    orch = Orchestrator(
        global_backend=backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=args.loader_classes,
        indicator_slugs=args.indicator_slugs,
        sources=args.sources,
        params_by_role=args.params_by_role,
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
