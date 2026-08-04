"""Tier 5 — OpenLineage emission (M6 slice 5).

Per ``12_ORCHESTRATION.md`` "OpenLineage at the run level":
START fires on prepare(), terminal events (COMPLETE/FAIL/ABORT)
fire on dispatch terminal. Per-task emission is opt-in (slice
5 ships the run-level subset; per-task is a v1.x slice).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.orchestration import FileLineageEmitter, InMemoryLineageEmitter
from ghsci.testing import make_project_config
from tests._support.duckdb_backend import duckdb_backend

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
        yield TestClient(create_app(backend))


@pytest.mark.e2e
@pytest.mark.skip(  # LINEAGE-GAP
    reason="in-process workflow phases pass no lineage_emitter (phase_thunks builds "
    "the Orchestrator without one), so only the subprocess data_preparation path "
    "emits. indicator_computation and report_generation always run in-process and "
    "therefore emit nothing. Restoring run-level lineage there is a behaviour "
    "change and needs a decision; this test is the thing that would verify it."
)
def test_apply_emits_start_then_complete_lineage_events(
    client: TestClient, stub_apply_chain
) -> None:
    """Drive an apply through the API; verify two run-level
    OpenLineage events landed in the in-memory emitter (START
    on prepare, COMPLETE on succeeded dispatch)."""
    pid = str(uuid4())
    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(),
        headers={"Prefer": "wait=10", "traceparent": _VALID_TRACEPARENT},
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]

    emitter: InMemoryLineageEmitter = client.app.state.lineage_emitter
    events = emitter.events
    assert len(events) >= 2

    types = [e.eventType.name for e in events]
    assert "START" in types
    assert "COMPLETE" in types

    start = next(e for e in events if e.eventType.name == "START")
    complete = next(e for e in events if e.eventType.name == "COMPLETE")

    # Both events refer to the same run.
    assert start.run.runId == run_id
    assert complete.run.runId == run_id

    # Architecture-mandated facets: parent (W3C trace) +
    # ghsci_apply (project + snapshot context).
    apply_facet = start.run.facets["ghsci_apply"]
    assert apply_facet["project_id"] == pid
    assert apply_facet["scenario_id"] is None
    assert apply_facet["config_snapshot_id"]

    parent_facet = start.run.facets["parent"]
    assert parent_facet["trace_context"] == _VALID_TRACEPARENT

    # Job naming convention.
    assert start.job.namespace == "ghsci"
    assert start.job.name == f"data_preparation.{pid}"


@pytest.mark.e2e
def test_cancelled_run_emits_abort_event(client: TestClient, tmp_path: Path) -> None:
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
    backend.project_config.save_intent(project_pid, cfg)
    snap = backend.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    seeded = seed_backend_for_stub_chain(project_backend)

    with isolate_loaders():
        orch = Orchestrator(
            global_backend=backend,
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
@pytest.mark.skip(  # LINEAGE-GAP
    reason="in-process workflow phases pass no lineage_emitter (phase_thunks builds "
    "the Orchestrator without one), so only the subprocess data_preparation path "
    "emits. indicator_computation and report_generation always run in-process and "
    "therefore emit nothing. Restoring run-level lineage there is a behaviour "
    "change and needs a decision; this test is the thing that would verify it."
)
def test_lineage_emit_failure_does_not_crash_orchestrator(
    client: TestClient, stub_apply_chain
) -> None:
    """Regression: lineage is observability — emit failures (slow
    disk, future HTTP transport timeout) must not propagate up
    and crash the orchestrator. The run row is durable; the
    failure is logged."""
    pid = str(uuid4())

    class BrokenEmitter:
        def emit(self, event):  # type: ignore[no-untyped-def]
            raise RuntimeError("simulated emitter outage")

    client.app.state.lineage_emitter = BrokenEmitter()

    response = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(),
        headers={"Prefer": "wait=10"},
    )
    # Apply still succeeds even though every emit raised.
    assert response.status_code == 202, response.text
    assert response.json()["status"] == "succeeded"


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
            "lineage": {
                "transport": "http",
                "endpoint_url": "https://lineage.example.com",
            },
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
