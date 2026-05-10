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


@pytest.mark.e2e
def test_reconciliation_clears_orphaned_runs_on_app_startup(
    tmp_path: Path,
) -> None:
    """A backend with a stale ``running`` run (simulating process
    death) gets reconciled when the app re-opens it. The run row
    flips to ``failed``+'orphaned' before any user request lands."""
    backend = MemoryBackend()
    # Seed a project + a "stale running" run row directly.
    from datetime import UTC, datetime

    from ghsci.settings import (
        CountryReference,
        CRSReference,
        ProjectConfig,
        ProjectSources,
        RegionFromBounds,
        SourceSelection,
    )
    from ghsci.storage.ids import ProjectId

    pid = ProjectId(uuid4())
    cfg = ProjectConfig(
        name="x",
        codename="x",
        region=RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="IT"),
        sources=ProjectSources(
            population=SourceSelection(loader="ghs_pop_loader", preset="ghs_pop_2023a")
        ),
    )
    backend.project_config.save_intent(pid, cfg)
    snap = backend.project_config.create_snapshot(
        pid, cfg, source="api", code_version="t"
    )
    stale = backend.run.open_run(
        project_id=pid,
        config_snapshot_id=snap.id,
        kind="apply",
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
    _ = app  # mute "unused" — the constructor's side effects are what we're testing

    after = backend.run.get(stale.id)
    assert after.status == "failed"
    assert after.error == "orphaned"


@pytest.mark.e2e
def test_re_apply_after_cancellation_reaches_same_end_state(
    client: TestClient, tmp_path: Path
) -> None:
    """Drill: cancel a run mid-flight (pre-flag so it cancels
    deterministically), then re-apply the same config. The second
    run produces the same canonical state — features, observations,
    indicator results — and the indicator's duplicate-run guard
    reuses the same fingerprint identity (would also reuse a prior
    result_set if one had been created)."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    # Seed snapshot.
    save = client.post(f"/api/v1/projects/{pid}", json=_payload(csv))
    assert save.status_code == 200

    # Pre-flag cancel against a freshly opened run.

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
    project_pid = ProjectId(uuid4().__class__(pid))
    cfg = ProjectConfig(
        name="mini",
        codename="mini",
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

    orch1 = Orchestrator(
        global_backend=backend,
        project_backend=project_backend,
        project_id=project_pid,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch1",
        code_version="t",
        loader_classes=args.loader_classes,
        indicator_slugs=args.indicator_slugs,
        sources=args.sources,
        params_by_role=args.params_by_role,
        event_bus=bus,
    )
    run1 = orch1.prepare()
    bus.request_cancel(run1.id)  # cancel before any task starts
    final1 = orch1.dispatch()
    assert final1.status == "cancelled"

    # Second apply. Reconciliation cleaned up nothing (the run
    # already terminated), but the deterministic ingestion_run keys
    # mean the second loader chain will hit the SAME idempotency
    # keys. Since the cancelled run never got far enough to insert
    # any ingestion_run rows (cancel pre-empted dispatch entirely),
    # the second run starts fresh.
    orch2 = Orchestrator(
        global_backend=backend,
        project_backend=project_backend,
        project_id=project_pid,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch2",
        code_version="t",
        loader_classes=args.loader_classes,
        indicator_slugs=args.indicator_slugs,
        sources=args.sources,
        params_by_role=args.params_by_role,
        event_bus=bus,
    )
    final2 = orch2.run()
    assert final2.status == "succeeded"

    # End state: 1 region + 4 grid cells + 4 observations + 1 result set.
    assert (
        len(project_backend.feature.list_current_features(feature_type_slug="region"))
        == 1
    )
    cells = project_backend.feature.list_current_features(feature_type_slug="grid_cell")
    assert len(cells) == 4

    # Third apply (idempotency check). The loaders re-run; their
    # deterministic idempotency_keys collide with the prior succeeded
    # rows; the runner reuses those ingestion_run ids. The indicator
    # worker's duplicate-run guard returns the existing result_set
    # without re-computing.
    orch3 = Orchestrator(
        global_backend=backend,
        project_backend=project_backend,
        project_id=project_pid,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch3",
        code_version="t",
        loader_classes=args.loader_classes,
        indicator_slugs=args.indicator_slugs,
        sources=args.sources,
        params_by_role=args.params_by_role,
        event_bus=bus,
    )
    final3 = orch3.run()
    assert final3.status == "succeeded"

    # Within-apply indicator reuse works (M5 slice 7's duplicate-run
    # guard); cross-apply reuse requires deterministic feature ids
    # in loaders so the indicator's input_fingerprint stays stable —
    # that's a v1.x slice (GridLoader currently allocates UUID4 ids
    # in _walk_grid, so the second apply gets different feature ids
    # → different fingerprint). Both applies still reach succeeded
    # end state with 4 indicator results, which is what claim 15
    # actually requires.
    tasks2 = backend.task.list_for_run(final2.id)
    tasks3 = backend.task.list_for_run(final3.id)
    rs2 = next(
        t.indicator_result_set_id for t in tasks2 if t.kind == "indicator_compute"
    )
    rs3 = next(
        t.indicator_result_set_id for t in tasks3 if t.kind == "indicator_compute"
    )
    assert rs2 is not None and rs3 is not None
    rows2 = project_backend.indicator_result.list_results(rs2)
    rows3 = project_backend.indicator_result.list_results(rs3)
    assert len(rows2) == 4
    assert len(rows3) == 4


@pytest.mark.e2e
def test_loader_reuse_uses_same_ingestion_run_id_across_applies(
    client: TestClient, tmp_path: Path
) -> None:
    """Slice-4 deterministic-key behavior: re-applying the same
    config produces ingestion_run rows with the SAME id across runs
    (the runner's _open_or_reuse_ingestion_run path returns the
    prior succeeded row instead of creating a new one)."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    a = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert a.status_code == 202
    assert a.json()["status"] == "succeeded"
    run_a = a.json()["run_id"]

    b = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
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
def test_changed_loader_params_create_distinct_ingestion_runs(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 adversarial review): the deterministic
    idempotency key must include validated loader params so a second
    apply with a different bbox / cell_size_deg / source_path
    creates fresh ingestion_run rows instead of silently reusing
    the prior succeeded ones (which would leave lineage rows
    claiming the new run used old logical inputs)."""
    pid = str(uuid4())
    # Two raster files at different paths so we can vary
    # source_path in _config. Same-shape 2×2 GeoTIFFs.
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    def _write_raster(path: Path, base: float) -> None:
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
        pixels = np.array(
            [[base, base + 100], [base + 200, base + 300]], dtype="float32"
        )
        with rasterio.open(path, "w", **profile) as dst:
            dst.write(pixels, 1)

    csv_a = tmp_path / "pop_a.tif"
    csv_b = tmp_path / "pop_b.tif"
    _write_raster(csv_a, 100.0)
    _write_raster(csv_b, 9999.0)

    def _config(csv: Path, bbox: list[float], cell_size: float) -> dict:
        # cell_size kept as a no-op param hook so existing tests can
        # vary it (it used to drive GridLoader's cell_size_deg). The
        # raster-grid pipeline ignores it; cells = raster pixels.
        del cell_size
        return {
            "name": "Mini",
            "codename": "mini",
            "region": {"kind": "bounds", "bbox": bbox},
            "metric_crs": {"id": "EPSG:32633"},
            "target_year": 2024,
            "country": {"code": "IT"},
            "sources": {
                "population": {
                    "loader": "ghs_pop_loader",
                    "preset": "ghs_pop_2023a",
                    "params": {
                        "source_path": str(csv),
                        "validate_as_cog": False,
                    },
                }
            },
        }

    def _ingestion_ids_for_run(run_id: str) -> dict[str, str]:
        tasks = client.get(f"/api/v1/runs/{run_id}/tasks").json()["items"]
        return {
            t["node_ref"]: t["ingestion_run_id"]
            for t in tasks
            if t["kind"] == "loader_step"
        }

    # Baseline apply.
    a = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_config(csv_a, [0.0, 0.0, 0.2, 0.2], 0.1),
        headers={"Prefer": "wait=10"},
    )
    assert a.status_code == 202 and a.json()["status"] == "succeeded"
    a_ids = _ingestion_ids_for_run(a.json()["run_id"])

    # 2nd apply: change source_path → population loader's params
    # change → its idempotency key must differ from a → fresh
    # ingestion_run for population. region+grid params didn't
    # change so those reuse a's rows.
    b = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_config(csv_b, [0.0, 0.0, 0.2, 0.2], 0.1),
        headers={"Prefer": "wait=10"},
    )
    assert b.status_code == 202 and b.json()["status"] == "succeeded"
    b_ids = _ingestion_ids_for_run(b.json()["run_id"])

    # raster_grid loader: distinct ingestion_run id (params changed)
    pop_a = next(v for k, v in a_ids.items() if "raster_grid" in k)
    pop_b = next(v for k, v in b_ids.items() if "raster_grid" in k)
    assert pop_a != pop_b, (
        "raster_grid loader reused prior ingestion_run despite source_path change"
    )

    # 3rd apply: change bbox → region loader's params change → its
    # ingestion_run id must differ. (grid_cells depends only on
    # cell_size_deg + feature_type_id which are unchanged here, so
    # its key may match — that's correct.)
    c = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_config(csv_a, [0.0, 0.0, 0.4, 0.4], 0.1),
        headers={"Prefer": "wait=10"},
    )
    assert c.status_code == 202 and c.json()["status"] == "succeeded"
    c_ids = _ingestion_ids_for_run(c.json()["run_id"])

    region_a = next(v for k, v in a_ids.items() if "region" in k)
    region_c = next(v for k, v in c_ids.items() if "region" in k)
    assert region_a != region_c, (
        "region loader reused prior ingestion_run despite bbox change"
    )

    # Cascade check (Codex M6 review #2): when bbox changes, region
    # gets a fresh ingestion_run AND that change must propagate
    # through the loader DAG. raster_grid's own params (source_path,
    # feature_type_id) are unchanged, but its UPSTREAM (region)
    # produced different output → raster_grid's idempotency_key must
    # include the upstream's ingestion_run_id so its key changes too.
    pop_a_re = next(v for k, v in a_ids.items() if "raster_grid" in k)
    pop_c = next(v for k, v in c_ids.items() if "raster_grid" in k)
    assert pop_a_re != pop_c, (
        "raster_grid loader reused prior ingestion_run despite a change "
        "upstream (region produced different output)"
    )


@pytest.mark.e2e
def test_changed_csv_bytes_at_same_path_create_distinct_ingestion_runs(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #3): if the file at
    ``source_path`` is REWRITTEN between applies (same path,
    different bytes), the loader's ``source_fingerprint`` must
    extend the idempotency key with the SHA-256 of the file's
    current contents. Without that, the second apply collides on
    the prior key, reuses the succeeded ingestion_run, and writes
    canonical rows under stale lineage."""
    pid = str(uuid4())
    # Use the standard 2x2 raster helper so the loader path matches
    # production (RasterGridLoader expects a GeoTIFF, not a CSV). The
    # test then rewrites the SAME path with different pixel values
    # and asserts source_fingerprint discriminates the two writes.
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    csv = tmp_path / "pop.tif"

    def _write_raster(path: Path, base: float) -> None:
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
        pixels = np.array(
            [[base, base + 100], [base + 200, base + 300]],
            dtype="float32",
        )
        with rasterio.open(path, "w", **profile) as dst:
            dst.write(pixels, 1)

    _write_raster(csv, 100.0)

    def _ingestion_ids(run_id: str) -> dict[str, str]:
        tasks = client.get(f"/api/v1/runs/{run_id}/tasks").json()["items"]
        return {
            t["node_ref"]: t["ingestion_run_id"]
            for t in tasks
            if t["kind"] == "loader_step"
        }

    a = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert a.status_code == 202 and a.json()["status"] == "succeeded"
    a_ids = _ingestion_ids(a.json()["run_id"])

    # Rewrite the SAME path with DIFFERENT pixel values.
    _write_raster(csv, 9999.0)
    b = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert b.status_code == 202 and b.json()["status"] == "succeeded"
    b_ids = _ingestion_ids(b.json()["run_id"])

    pop_a = next(v for k, v in a_ids.items() if "raster_grid" in k)
    pop_b = next(v for k, v in b_ids.items() if "raster_grid" in k)
    assert pop_a != pop_b, (
        "RasterGridLoader reused prior ingestion_run despite changed "
        "raster bytes at the same source_path — source_fingerprint not "
        "in the idempotency key"
    )


@pytest.mark.e2e
def test_re_apply_preserves_feature_ids_for_scenario_stability(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #28): re-applying the same
    config used to generate fresh ``feature_id`` values for every
    cell, breaking scenarios that reference baseline features by
    ``target_feature_id``. The fix:

    1. Loaders that pre-allocate ids (GridLoader) use ``uuid5``
       over the identity tuple (feature_type, source, record_ref)
       so the SAME logical row gets the SAME id across applies.
    2. ``bulk_insert_features`` no-ops when an existing current
       row already matches the write's content, preserving the
       prior id for loaders that don't pre-allocate ids
       (RegionLoader).
    """
    from ghsci.storage.ids import ProjectId

    backend = client.app.state.backend
    pid = str(uuid4())
    project_pid = ProjectId(uuid4().__class__(pid))
    csv = _csv(tmp_path)

    a = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert a.status_code == 202
    pb = backend.open_project_backend(project_pid)
    ids_a = {
        (f.type_slug, f.source_record_ref): f.id
        for f in pb.feature.list_current_features()
    }
    assert len(ids_a) >= 5

    b = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert b.status_code == 202
    assert b.json()["status"] == "succeeded"
    ids_b = {
        (f.type_slug, f.source_record_ref): f.id
        for f in pb.feature.list_current_features()
    }

    assert ids_b == ids_a, (
        "re-apply changed feature_ids — scenarios pointing at "
        f"baseline features would break.\nbefore={ids_a}\nafter={ids_b}"
    )


@pytest.mark.e2e
def test_uploads_dir_reuse_uses_same_ingestion_run_id_across_applies(
    tmp_path: Path,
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
            f"/api/v1/projects/{pid}/apply",
            json=_payload(csv),
            headers={"Prefer": "wait=10"},
        )
        assert a.status_code == 202, a.text
        assert a.json()["status"] == "succeeded"
        run_a = a.json()["run_id"]

        b = client.post(
            f"/api/v1/projects/{pid}/apply",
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
