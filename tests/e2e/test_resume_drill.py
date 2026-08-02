"""Tier 5 — resume-after-failure drill (M6 slice 4).

Per ``19_POPULATION_VERTICAL_SLICE.md`` claim 15 + ``12_ORCHESTRATION.md``
"Idempotency at task dispatch (resume support)":

- A run interrupted mid-flight (process death, cancellation, etc.)
  leaves orphaned ``running``/``pending`` rows.
- Reconciliation on app startup flips those rows to ``failed``
  with ``error='orphaned'`` so they don't block subsequent applies.
- A re-apply with the same config produces the same end state:
  - Loaders re-run with deterministic idempotency_key, hitting the
    prior succeeded ingestion_run row when present (canonical
    writes are idempotent on source_record_ref).
  - The IndicatorWorker's duplicate-run guard reuses any prior
    succeeded indicator_result_set with the same fingerprint.

Slice 4 ships the minimum that satisfies claim 15 — the architecture's
loader-level reuse optimization (skip the data path entirely, not
just the catalog row) lands when v1.x adds per-loader DB read-back
plumbing. Documented in
``docs/architecture/M6_ACCEPTANCE.md`` (slice 6 ships that doc).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.settings import RegionFromBounds
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.skip(  # PORT-TO-WORKFLOW
    reason="drives the deleted legacy run API (POST data-preparation/run / indicators/run / GET+SSE /runs); scenarios must be re-expressed against POST /workflow-runs + the workflow-state poll — tracked follow-up"
)


def _payload(csv: Path | None = None) -> dict:
    """Complete, apply-valid config via the shared factory (mandatory
    Mode-B OSM + metadata included). When ``csv`` is given it becomes
    the population ``source_path`` (used by the ingestion-run reuse
    tests that stage a real raster)."""
    population = (
        make_population_source(
            params={"source_path": str(csv), "validate_as_cog": False}
        )
        if csv is not None
        else None
    )
    return make_project_config(
        name="Mini",
        codename="mini",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        target_year=2024,
        population=population,
    ).model_dump(mode="json", by_alias=True)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with duckdb_backend(tmp_path) as backend:
        yield TestClient(create_app(backend))


@pytest.mark.e2e
def test_reconciliation_clears_orphaned_runs_on_app_startup(
    tmp_path: Path,
) -> None:
    """A backend with a stale ``running`` run (simulating process
    death) gets reconciled when the app re-opens it. The run row
    flips to ``failed``+'orphaned' before any user request lands."""
    # Seed a project + a "stale running" run row directly.
    from datetime import UTC, datetime

    from ghsci.storage.ids import ProjectId

    with duckdb_backend(tmp_path) as backend:
        pid = ProjectId(uuid4())
        cfg = make_project_config()
        backend.project_config.save_intent(pid, cfg)
        snap = backend.project_config.create_snapshot(
            pid, cfg, source="api", code_version="t"
        )
        stale = backend.run.open_run(
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="data_preparation",
            intent_json={},
            scenario_id=None,
            created_by="t",
            code_version="t",
        )
        backend.run.mark_run_running(stale.id, started_at=datetime.now(UTC))
        assert backend.run.get(stale.id).status == "running"

        # Open a FastAPI app over this backend — reconciliation fires
        # in create_app.
        app = create_app(backend)
        _ = app  # mute "unused" — the constructor's side effects are tested

        after = backend.run.get(stale.id)
        assert after.status == "failed"
        assert after.error == "orphaned"


@pytest.mark.e2e
def test_project_backend_open_reconciles_orphaned_indicator_result_sets(
    tmp_path: Path,
) -> None:
    """Per-project reconciliation must clear stale running result_sets left by a
    killed indicator worker, not just global run/task rows."""
    from datetime import UTC, datetime

    from ghsci.settings import DeploymentConfig
    from ghsci.storage.duckdb import DuckdbBackend
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId, TaskId
    from ghsci.storage.interfaces.indicator_catalog import (
        CatalogManifest,
        IndicatorDefinitionRow,
    )

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "global.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
            },
            "executor": {"reconcile_orphaned_at_startup": False},
        }
    )
    pid = ProjectId(uuid4())

    backend = DuckdbBackend(deployment)
    try:
        pb = backend.open_project_backend(pid)
        pb.indicator_catalog.sync(
            CatalogManifest(
                definitions=[
                    IndicatorDefinitionRow(
                        slug="pop_per_sqkm",
                        name="Population density",
                        version="v1",
                        status="active",
                        computation_kind="direct",
                        implementation_ref="tests:pop",
                        result_grain="grid_cell",
                        value_type="numeric",
                        synced_at=datetime.now(UTC),
                    )
                ],
                inputs=[],
                dependencies=[],
                manifest_hash="h",
            )
        )
        stale = pb.indicator_result.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint="fp",
            code_version="test",
        )
        assert pb.indicator_result.get_result_set(stale.id).status == "running"
    finally:
        backend.close()

    recovered_deployment = deployment.model_copy(
        update={
            "executor": deployment.executor.model_copy(
                update={"reconcile_orphaned_at_startup": True}
            )
        }
    )
    recovered_backend = DuckdbBackend(recovered_deployment)
    try:
        reopened = recovered_backend.open_project_backend(pid)
        assert reopened.indicator_result.get_result_set(stale.id).status == "failed"
    finally:
        recovered_backend.close()


# NOTE (mandatory-OSM conversion): the real-loader idempotency / feature-id
# drills that used to live here — re-apply end state, changed params / changed
# bytes → distinct ingestion runs, feature-id stability — moved to
# ``tests/integration/test_real_chain_idempotency.py``. They need the real
# [Region, RasterGrid] chain driven directly through the Orchestrator (a real
# /apply now resolves the mandatory OSM chain, whose network fetch hangs).


@pytest.mark.e2e
def test_loader_reuse_uses_same_ingestion_run_id_across_applies(
    client: TestClient, stub_apply_chain
) -> None:
    """Slice-4 deterministic-key behavior: re-applying the same
    config produces ingestion_run rows with the SAME id across runs
    (the runner's _open_or_reuse_ingestion_run path returns the
    prior succeeded row instead of creating a new one)."""
    pid = str(uuid4())

    a = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(),
        headers={"Prefer": "wait=10"},
    )
    assert a.status_code == 202
    assert a.json()["status"] == "succeeded"
    run_a = a.json()["run_id"]

    b = client.post(
        f"/api/v1/projects/{pid}/data-preparation/run",
        json=_payload(),
        headers={"Prefer": "wait=10"},
    )
    assert b.status_code == 202
    assert b.json()["status"] == "succeeded"
    run_b = b.json()["run_id"]
    assert run_b != run_a

    # Loader tasks across the two runs reference the SAME
    # ingestion_run_id (deterministic-key reuse).
    tasks_a = client.get(f"/api/v1/runs/{run_a}/tasks").json()["items"]
    tasks_b = client.get(f"/api/v1/runs/{run_b}/tasks").json()["items"]
    by_node_a = {t["node_ref"]: t for t in tasks_a if t["kind"] == "loader_step"}
    by_node_b = {t["node_ref"]: t for t in tasks_b if t["kind"] == "loader_step"}
    for node_ref, task_a in by_node_a.items():
        task_b = by_node_b[node_ref]
        assert task_a["ingestion_run_id"] is not None
        assert task_a["ingestion_run_id"] == task_b["ingestion_run_id"], (
            f"loader {node_ref} did not reuse the prior ingestion_run "
            f"({task_a['ingestion_run_id']} vs {task_b['ingestion_run_id']})"
        )


@pytest.mark.e2e
def test_uploads_dir_reuse_uses_same_ingestion_run_id_across_applies(
    tmp_path: Path, stub_apply_chain
) -> None:
    """Regression (Codex M6 review #18): under production
    ``uploads_dir`` the API stages every uploaded file into a fresh
    temp path per request. The idempotency key must NOT include
    that staged path or identical applies of unchanged bytes would
    create distinct ingestion_run rows on every retry, defeating the
    reuse contract this whole subsystem rests on. Logical content
    identity is covered by ``source_content_sha256``."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    # Build the raster directly under uploads/ (the API path-sandbox
    # accepts any file inside uploads_dir).
    csv = uploads / "pop.tif"
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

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
    with rasterio.open(csv, "w", **profile) as dst:
        dst.write(pixels, 1)

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                "uploads_dir": str(uploads),
            },
        }
    )
    app = create_app_from_deployment(deployment)
    try:
        client = TestClient(app)
        pid = str(uuid4())
        a = client.post(
            f"/api/v1/projects/{pid}/data-preparation/run",
            json=_payload(csv),
            headers={"Prefer": "wait=10"},
        )
        assert a.status_code == 202, a.text
        assert a.json()["status"] == "succeeded"
        run_a = a.json()["run_id"]

        b = client.post(
            f"/api/v1/projects/{pid}/data-preparation/run",
            json=_payload(csv),
            headers={"Prefer": "wait=10"},
        )
        assert b.status_code == 202, b.text
        assert b.json()["status"] == "succeeded"
        run_b = b.json()["run_id"]
        assert run_b != run_a

        tasks_a = client.get(f"/api/v1/runs/{run_a}/tasks").json()["items"]
        tasks_b = client.get(f"/api/v1/runs/{run_b}/tasks").json()["items"]
        by_node_a = {t["node_ref"]: t for t in tasks_a if t["kind"] == "loader_step"}
        by_node_b = {t["node_ref"]: t for t in tasks_b if t["kind"] == "loader_step"}
        for node_ref, task_a in by_node_a.items():
            task_b = by_node_b[node_ref]
            assert task_a["ingestion_run_id"] is not None
            assert task_a["ingestion_run_id"] == task_b["ingestion_run_id"], (
                f"loader {node_ref} did not reuse the prior ingestion_run "
                f"under uploads_dir staging "
                f"({task_a['ingestion_run_id']} vs {task_b['ingestion_run_id']})"
            )
    finally:
        app.state.backend.close()
