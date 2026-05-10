"""Tier 5 — OpenLineage emission (M6 slice 5).

Per ``12_ORCHESTRATION.md`` "OpenLineage at the run level":
START fires on prepare(), terminal events (COMPLETE/FAIL/ABORT)
fire on dispatch terminal. Per-task emission is opt-in (slice
5 ships the run-level subset; per-task is a v1.x slice).
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.orchestration import FileLineageEmitter, InMemoryLineageEmitter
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


@pytest.mark.e2e
def test_apply_emits_start_then_complete_lineage_events(
    client: TestClient, tmp_path: Path
) -> None:
    """Drive an apply through the API; verify two run-level
    OpenLineage events landed in the in-memory emitter (START
    on prepare, COMPLETE on succeeded dispatch)."""
    pid = str(uuid4())
    csv = _csv(tmp_path)
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10", "traceparent": "00-abc123-def456-01"},
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]

    emitter: InMemoryLineageEmitter = client.app.state.lineage_emitter
    events = emitter.events
    assert len(events) >= 2

    types = [e.eventType for e in events]
    assert "START" in types
    assert "COMPLETE" in types

    start = next(e for e in events if e.eventType == "START")
    complete = next(e for e in events if e.eventType == "COMPLETE")

    # Both events refer to the same run.
    assert start.run["runId"] == run_id
    assert complete.run["runId"] == run_id

    # Architecture-mandated facets: parent (W3C trace) +
    # ghsci_apply (project + snapshot context).
    apply_facet = start.run["facets"]["ghsci_apply"]
    assert apply_facet["project_id"] == pid
    assert apply_facet["scenario_id"] is None
    assert apply_facet["config_snapshot_id"]

    parent_facet = start.run["facets"]["parent"]
    assert parent_facet["trace_context"] == "00-abc123-def456-01"

    # Job naming convention.
    assert start.job["namespace"] == "ghsci"
    assert start.job["name"] == f"apply.{pid}"


@pytest.mark.e2e
def test_cancelled_run_emits_abort_event(client: TestClient, tmp_path: Path) -> None:
    """A pre-flagged cancellation produces a START + ABORT pair
    (not COMPLETE/FAIL). Verifies the event_type_for_status mapping."""
    pid = str(uuid4())
    csv = _csv(tmp_path)
    # Save snapshot first.
    client.post(f"/api/v1/projects/{pid}", json=_payload(csv))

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
    emitter: InMemoryLineageEmitter = client.app.state.lineage_emitter
    project_pid = ProjectId(uuid4().__class__(pid))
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
    snap = backend.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(cfg, project_backend)

    orch = Orchestrator(
        global_backend=backend,
        project_backend=project_backend,
        project_id=project_pid,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch",
        code_version="t",
        loader_classes=args.loader_classes,
        indicator_slugs=args.indicator_slugs,
        sources=args.sources,
        params_by_role=args.params_by_role,
        event_bus=bus,
        lineage_emitter=emitter,
    )
    run_row = orch.prepare()
    bus.request_cancel(run_row.id)
    final = orch.dispatch()
    assert final.status == "cancelled"

    types = [e.eventType for e in emitter.events if e.run["runId"] == str(run_row.id)]
    assert types == ["START", "ABORT"]


@pytest.mark.e2e
def test_lineage_emit_failure_does_not_crash_orchestrator(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression: lineage is observability — emit failures (slow
    disk, future HTTP transport timeout) must not propagate up
    and crash the orchestrator. The run row is durable; the
    failure is logged."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    class BrokenEmitter:
        def emit(self, event):  # type: ignore[no-untyped-def]
            raise RuntimeError("simulated emitter outage")

    client.app.state.lineage_emitter = BrokenEmitter()

    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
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

    from ghsci.orchestration.lineage import OpenLineageEvent

    root = tmp_path / "lineage"
    emitter = FileLineageEmitter(root)

    run_id = str(uuid4())
    e1 = OpenLineageEvent(
        eventType="START",
        eventTime=datetime.now(UTC),
        run={"runId": run_id, "facets": {}},
        job={"namespace": "ghsci", "name": "apply.x", "facets": {}},
        producer="ghsci/test",
    )
    e2 = e1.model_copy(update={"eventType": "COMPLETE"})
    emitter.emit(e1)
    emitter.emit(e2)

    target = root / f"{run_id}.jsonl"
    assert target.exists()
    lines = target.read_text().strip().splitlines()
    assert len(lines) == 2
    parsed = [json.loads(line) for line in lines]
    assert [p["eventType"] for p in parsed] == ["START", "COMPLETE"]
