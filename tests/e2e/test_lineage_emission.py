"""Tier 5 — OpenLineage emission (M6 slice 5).

Per ``12_ORCHESTRATION.md`` "OpenLineage at the run level":
START fires on prepare(), terminal events (COMPLETE/FAIL/ABORT)
fire on dispatch terminal. Per-task emission is opt-in (slice
5 ships the run-level subset; per-task is a v1.x slice).
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.orchestration import FileLineageEmitter, InMemoryLineageEmitter
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.progress import plane_progress
from tests._support.workflow_plane import make_control_plane
from tests.e2e.conftest import phase_of, run_workflow, seed_draft, workflow_config
from tests.e2e.test_indicator_run_endpoint import (
    _INDICATORS,
    _ingest,
    _seed_population_observations,
)


def _emitted(tmp_path: Path) -> list[dict]:
    """Every OpenLineage event the run wrote, as parsed JSONL."""
    paths = sorted(tmp_path.rglob("lineage*")) + sorted(tmp_path.rglob("*.jsonl"))
    files = [p for p in dict.fromkeys(paths) if p.is_file()]
    assert files, f"no lineage file under {tmp_path}"
    return [
        json.loads(line)
        for path in files
        for line in path.read_text().splitlines()
        if line.strip()
    ]


_TERMINAL = frozenset({"COMPLETE", "FAIL", "ABORT"})


def _emitted_through_terminal(tmp_path: Path, run_id: str) -> list[dict]:
    """``_emitted`` once ``run_id``'s terminal event is among them.

    A phase reads as finished once its run row is terminal, and the run's
    terminal event is emitted just after that write (``finalize_run``), so a
    read the moment the phase finishes can find START alone."""
    deadline = time.monotonic() + 10
    while True:
        events = _emitted(tmp_path)
        done = any(
            e["eventType"] in _TERMINAL and e["run"]["runId"] == run_id for e in events
        )
        if done or time.monotonic() > deadline:
            return events
        time.sleep(0.05)


# A W3C-valid traceparent (32-hex trace-id + 16-hex span-id). The request
# middleware validates + normalizes the inbound traceparent, regenerating any
# malformed value — so trace_context propagates verbatim only when well-formed.
_VALID_TRACEPARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"


def _payload() -> dict:
    # Complete, apply-valid config via the shared factory. Loader
    # execution is stubbed (``stub_apply_chain`` / the explicit stub
    # chain) so no real raster/OSM source is read.
    return make_project_config().model_dump(mode="json", by_alias=True)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(
            create_app(backend, control_plane=make_control_plane(tmp_path))
        )


@pytest.mark.e2e
def test_a_workflow_phase_emits_start_then_complete_lineage(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Run-level lineage for an IN-PROCESS phase.

    This is the case that silently produced nothing: only the subprocess worker
    built an emitter, so a phase's lineage depended on which executor it landed
    on — and indicator computation, which always runs in process, emitted none
    at all.
    """
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )
    assert state["status"] == "succeeded"

    # Read what the deployment's real FileLineageEmitter wrote, rather than
    # swapping in a buffer: the emitter is captured by the launch context at
    # startup, so a post-hoc reassignment of app.state would not be seen.
    events = _emitted_through_terminal(
        tmp_path, phase_of(state, "data_preparation")["id"]
    )
    types = [event["eventType"] for event in events]
    assert "START" in types, f"no START among {types}"
    assert "COMPLETE" in types, f"no COMPLETE among {types}"

    start = next(e for e in events if e["eventType"] == "START")
    complete = next(e for e in events if e["eventType"] == "COMPLETE")
    # Both name the same execution — the phase run IS the run id here.
    assert start["run"]["runId"] == complete["run"]["runId"]
    assert start["run"]["facets"]["ghsci_apply"]["project_id"] == pid
    assert start["job"]["namespace"] == "ghsci"
    assert start["job"]["name"] == f"data_preparation.{pid}"


@pytest.mark.e2e
def test_an_indicator_phase_emits_lineage_under_its_own_job(
    workflow_client: TestClient, tmp_path: Path, stub_apply_chain: Any
) -> None:
    """Indicator computation runs through the same orchestrator as data
    preparation, and its events used to carry that phase's job name."""
    pid = str(uuid4())
    _ingest(workflow_client, pid, tmp_path)
    _seed_population_observations(workflow_client, pid, stub_apply_chain)

    state = run_workflow(workflow_client, pid, **_INDICATORS)

    assert state["status"] == "succeeded", state
    phase_id = phase_of(state, "indicator_computation")["id"]
    assert [
        (e["eventType"], e["job"]["name"])
        for e in _emitted_through_terminal(tmp_path, phase_id)
        if e["run"]["runId"] == phase_id
    ] == [
        ("START", f"indicator_computation.{pid}"),
        ("COMPLETE", f"indicator_computation.{pid}"),
    ]


@pytest.mark.e2e
def test_a_broken_lineage_emitter_does_not_fail_the_phase(
    workflow_client: TestClient,
    tmp_path: Path,
    stub_apply_chain: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lineage is observability. An emit failure — a slow disk, a future HTTP
    transport timing out — must not take the phase down with it."""

    def _outage(event: Any) -> None:
        raise RuntimeError("simulated emitter outage")

    # Patch the METHOD on the live emitter. The launch context holds this exact
    # object from startup, so rebinding app.state.lineage_emitter would leave
    # the phase using the original.
    monkeypatch.setattr(workflow_client.app.state.lineage_emitter, "emit", _outage)
    pid = str(uuid4())
    seed_draft(workflow_client, pid, workflow_config(tmp_path))

    state = run_workflow(
        workflow_client,
        pid,
        scope="phase_only",
        start_phase="data_preparation",
        target_phase="data_preparation",
    )

    assert state["status"] == "succeeded", "a failed emit took the phase down"


@pytest.mark.e2e
def test_cancelled_run_emits_abort_event(
    client: TestClient, plane: SqliteControlPlane, tmp_path: Path
) -> None:
    """A pre-flagged cancellation produces a START + ABORT pair
    (not COMPLETE/FAIL). Verifies the event_type_for_status mapping."""
    pid = str(uuid4())

    from ghsci.orchestration import Orchestrator
    from ghsci.storage.ids import ProjectId
    from tests._support.stub_chain import (
        isolate_loaders,
        seed_backend_for_stub_chain,
        stub_loader_chain,
    )

    backend = client.app.state.backend
    bus = client.app.state.event_bus
    emitter: InMemoryLineageEmitter = client.app.state.lineage_emitter
    project_pid = ProjectId(uuid4().__class__(pid))
    cfg = make_project_config()
    # Seed the project row + snapshot directly via the repository.
    seed_project(plane.project_config, project_pid, cfg)
    snap = plane.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    seeded = seed_backend_for_stub_chain(project_backend)

    with isolate_loaders():
        orch = Orchestrator(
            global_backend=plane_progress(plane, project_pid),
            project_backend=project_backend,
            project_id=project_pid,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="t",
            loader_classes=stub_loader_chain(seeded),
            indicator_slugs=[],
            sources={
                "region": seeded["region_src"],
                "grid_cells": seeded["grid_src"],
            },
            params_by_role={"region": {}, "grid_cells": {}},
            event_bus=bus,
            lineage_emitter=emitter,
        )
        run_row = orch.prepare()
        bus.request_cancel(run_row.id)
        final = orch.dispatch()
    assert final.status == "cancelled"

    types = [e.eventType.name for e in emitter.events if e.run.runId == str(run_row.id)]
    assert types == ["START", "ABORT"]


@pytest.mark.e2e
def test_create_app_from_deployment_rejects_http_transport_until_implemented(
    tmp_path: Path,
) -> None:
    """Regression: previously, transport='http' silently fell back to
    an InMemory buffer (events lost on process exit). Now the
    runtime refuses unsupported transports loudly."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                # Test focuses on lineage transport — opt into
                # unrestricted uploads so the new uploads_dir
                # safety check doesn't fire first.
                "allow_unrestricted_uploads": True,
            },
            "lineage": {"transport": "http"},
        }
    )
    with pytest.raises(NotImplementedError, match="http"):
        create_app_from_deployment(deployment)


@pytest.mark.e2e
def test_create_app_from_deployment_rejects_file_transport_without_path(
    tmp_path: Path,
) -> None:
    """Regression: transport='file' with file_path=None previously
    fell back to InMemory. Now raises ValueError naming the field
    that needs setting."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                # Test focuses on lineage transport — opt into
                # unrestricted uploads so the new uploads_dir
                # safety check doesn't fire first.
                "allow_unrestricted_uploads": True,
            },
            "lineage": {"transport": "file", "file_path": None},
        }
    )
    with pytest.raises(ValueError, match="file_path"):
        create_app_from_deployment(deployment)


@pytest.mark.e2e
def test_file_lineage_emitter_writes_jsonl(tmp_path: Path) -> None:
    """``FileLineageEmitter`` produces one JSONL line per event
    under ``<root>/<run_id>.jsonl``. Verifies the production
    transport without standing up the full FastAPI app."""
    from datetime import UTC, datetime

    from openlineage.client.run import Job, Run, RunEvent, RunState

    root = tmp_path / "lineage"
    emitter = FileLineageEmitter(root)

    run_id = str(uuid4())

    def _event(state: RunState) -> RunEvent:
        return RunEvent(
            eventType=state,
            eventTime=datetime.now(UTC).isoformat(),
            run=Run(runId=run_id, facets={}),
            job=Job(namespace="ghsci", name="apply.x", facets={}),
            producer="ghsci/test",
        )

    emitter.emit(_event(RunState.START))
    emitter.emit(_event(RunState.COMPLETE))

    target = root / f"{run_id}.jsonl"
    assert target.exists()
    lines = target.read_text().strip().splitlines()
    assert len(lines) == 2
    parsed = [json.loads(line) for line in lines]
    assert [p["eventType"] for p in parsed] == ["START", "COMPLETE"]
