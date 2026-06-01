"""Tier 5 — ``POST /api/v1/projects/{id}/apply`` launches an orchestrator
run; ``GET /runs/{id}`` and ``GET /runs/{id}/tasks`` expose its state.

Per ``12_ORCHESTRATION.md`` "API surface": apply is project-level
idempotent (one in-flight run per ``(project_id, scenario_id)``) and
returns ``run_id`` so clients can poll without re-issuing apply.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ghsci.api import create_app
from ghsci.storage.memory import MemoryBackend


def _csv(tmp_path: Path) -> Path:
    """Tiny GeoTIFF for the population source. Function name kept as
    ``_csv`` to minimise diff churn after the GhsPopLoader removal —
    population is now a raster source consumed by RasterGridLoader.
    2×2 pixels covering bbox (0, 0)→(0.2, 0.2), one value per pixel —
    produces exactly 4 grid_cell features (matching the legacy
    4-row CSV that GridLoader tessellated into 4 cells)."""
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


def _payload(csv_path: Path) -> dict:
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
                "params": {
                    "source_path": str(csv_path),
                    "validate_as_cog": False,
                },
            }
        },
    }


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(MemoryBackend()))


@pytest.mark.e2e
def test_apply_creates_run_and_returns_run_id(
    client: TestClient, tmp_path: Path
) -> None:
    """Slice-2 happy path: apply with valid config + reachable
    source CSV → orchestrator runs to completion within wait
    budget, response carries the resolved run_id and Location
    points at /runs/{id}."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["project_id"] == pid
    assert body["status"] == "succeeded"
    assert body["run_id"]
    assert response.headers["Location"] == f"/api/v1/runs/{body['run_id']}"
    assert response.headers.get("Preference-Applied") == "wait=10"

    # GET /runs/{id} reflects the same terminal state.
    detail = client.get(f"/api/v1/runs/{body['run_id']}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["status"] == "succeeded"
    assert detail_body["task_counts"]["total"] == 3  # 2 loaders + 1 indicator
    assert detail_body["task_counts"]["succeeded"] == 3
    assert detail_body["duration_ms"] is not None and detail_body["duration_ms"] >= 0

    # GET /runs/{id}/tasks shows individual task progression.
    tasks = client.get(f"/api/v1/runs/{body['run_id']}/tasks").json()
    assert len(tasks["items"]) == 3
    statuses = [t["status"] for t in tasks["items"]]
    assert all(s == "succeeded" for s in statuses)


@pytest.mark.e2e
def test_get_run_returns_404_problem_for_unknown_id(client: TestClient) -> None:
    response = client.get(f"/api/v1/runs/{uuid4()}")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "not_found"
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.e2e
def test_apply_is_project_level_idempotent_returns_existing_in_flight_run(
    client: TestClient, tmp_path: Path
) -> None:
    """A second apply while the first is in-flight returns the
    existing run id instead of starting a new one (per
    12_ORCHESTRATION.md "API surface").

    Seeds an in-flight run directly so the assertion isn't racy
    against background dispatch timing."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    # Seed the project + a snapshot so save_intent + create_snapshot
    # idempotency don't intercept us.
    client.post(f"/api/v1/projects/{pid}", json=_payload(csv))

    backend = client.app.state.backend
    from ghsci.storage.ids import ProjectId

    project_pid = ProjectId(uuid4().__class__(pid))
    # Use the snapshot just created above.
    snapshots = backend.project_config.list_snapshots(project_pid)
    # Snapshot only exists after first apply; seed via apply with
    # wait=10 so the first run completes before we open a manual
    # pending run.
    first = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert first.status_code == 202
    snapshots = backend.project_config.list_snapshots(project_pid)
    assert len(snapshots) >= 1

    # Seed an in-flight (pending) run for this project. Identity
    # hash matches what the API would compute for this payload —
    # without uploads_dir, identity == config_hash (per
    # ``_apply_identity``).
    seeded = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snapshots[0].id,
        kind="apply",
        intent_json={"identity_hash": snapshots[0].config_hash},
        scenario_id=None,
        created_by="seed",
        code_version="seed",
    )

    # Next apply should return the seeded in-flight run.
    second = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
    )
    assert second.status_code == 202
    assert second.json()["run_id"] == str(seeded.id)
    assert second.headers["Location"] == f"/api/v1/runs/{seeded.id}"


@pytest.mark.e2e
def test_apply_failed_loader_marks_run_failed_visible_via_get(
    client: TestClient, tmp_path: Path
) -> None:
    """Apply with unreachable source_path: the run starts, the
    population loader fails, the run aggregates to ``failed``,
    and the failure is visible via ``GET /runs/{id}``."""
    pid = str(uuid4())
    bogus_csv = tmp_path / "missing.csv"
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(bogus_csv),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "failed"

    detail = client.get(f"/api/v1/runs/{body['run_id']}").json()
    assert detail["status"] == "failed"
    assert detail["task_counts"]["failed"] == 1
    assert detail["task_counts"]["skipped"] >= 1


@pytest.mark.e2e
def test_apply_does_not_create_zero_uuid_scratch_dir(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: slice-2 originally constructed the orchestrator
    with a placeholder ``UUID(int=0)`` and re-pointed it after
    prepare(), but the placeholder mkdir leaked a
    ``00000000-0000-0000-0000-000000000000`` directory under tempdir
    on every apply. After the fix, mkdir is materialized inside
    ``prepare()`` using the real run_id only."""
    fake_temp = tmp_path / "fake_temp"
    fake_temp.mkdir()
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(fake_temp))

    csv = _csv(tmp_path)
    pid = str(uuid4())
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202
    run_id = response.json()["run_id"]

    scratch_root = fake_temp / "ghsci-scratch"
    if scratch_root.exists():
        children = sorted(p.name for p in scratch_root.iterdir())
        # The real run_id directory may exist; the placeholder must not.
        assert "00000000-0000-0000-0000-000000000000" not in children
        # And the run-id dir is the only one (this fresh tempdir)
        assert children == [run_id], f"unexpected scratch entries: {children}"


@pytest.mark.e2e
def test_apply_returns_409_when_in_flight_run_has_different_config_hash(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 adversarial review): a second apply with
    a different config hash while a run is in-flight must NOT
    silently swap the project's saved intent + create a fresh
    snapshot then return the OLD run's id. The endpoint now refuses
    with 409 ``in_flight_config_conflict`` so the client can wait
    or POST /cancel before retrying."""
    pid = str(uuid4())
    csv = _csv(tmp_path)

    # Save snapshot via a save-only POST so we have a project +
    # snapshot to attach a manually-seeded in-flight run to.
    seed_resp = client.post(f"/api/v1/projects/{pid}", json=_payload(csv))
    assert seed_resp.status_code == 200

    # Drive a real apply to produce a snapshot row, then seed a
    # fresh pending run referencing that snapshot — simulates a
    # concurrent in-flight apply.
    first = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert first.status_code == 202
    first_snap_id = first.json()["snapshot_id"]

    backend = client.app.state.backend
    from ghsci.storage.ids import ConfigSnapshotId, ProjectId

    project_pid = ProjectId(uuid4().__class__(pid))
    snap_id = ConfigSnapshotId(uuid4().__class__(first_snap_id))
    seeded = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snap_id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="seed",
        code_version="seed",
    )

    # Modify the config — bbox change → different hash → 409.
    different = _payload(csv)
    different["region"]["bbox"] = [0.0, 0.0, 0.5, 0.5]
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=different,
    )
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "in_flight_config_conflict"
    assert body["context"]["in_flight_run_id"] == str(seeded.id)
    assert (
        body["context"]["request_config_hash"]
        != body["context"]["in_flight_config_hash"]
    )
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.e2e
def test_apply_with_short_wait_does_not_abort_background_dispatch(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (Codex M6 review #6): when ``Prefer: wait=N``
    times out, the API must NOT cancel the dispatch future
    underneath the orchestrator. ``asyncio.wait_for`` on an
    executor future cancels it on timeout — which, for an executor
    future not yet scheduled, prevents ``orch.dispatch()`` from
    running at all. The fix wraps the future in
    ``asyncio.shield`` so the timeout abandons the wait_for waiter
    but the underlying dispatch keeps its slot.

    To force the timing path: monkeypatch ``Orchestrator.dispatch``
    to sleep before delegating. With a tiny ``Prefer: wait`` the
    handler returns ``running``; we then poll until the run
    reaches a terminal status. Without shield, the dispatch
    future is cancelled and the run stays ``running`` forever —
    test would hang and time out. With shield, dispatch completes
    and the run reaches ``succeeded`` after the artificial delay."""
    import time as _time

    from ghsci.orchestration import Orchestrator

    original_dispatch = Orchestrator.dispatch

    def _slow_dispatch(self):  # type: ignore[no-untyped-def]
        _time.sleep(0.3)
        return original_dispatch(self)

    monkeypatch.setattr(Orchestrator, "dispatch", _slow_dispatch)

    pid = str(uuid4())
    csv = _csv(tmp_path)
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=1"},  # less than the 0.3s sleep + dispatch work
    )
    assert response.status_code == 202
    body = response.json()
    run_id = body["run_id"]
    # Wait may or may not have caught the terminal status depending on
    # exact dispatch latency. The contract is: terminal status MUST be
    # reachable shortly after via GET /runs/{id}, regardless of
    # whether wait_for timed out.

    # Poll up to 5s — well beyond the 0.3s dispatch delay. Without
    # shield, this would never become terminal.
    deadline = _time.time() + 5.0
    final = None
    while _time.time() < deadline:
        detail = client.get(f"/api/v1/runs/{run_id}").json()
        if detail["status"] in (
            "succeeded",
            "partial_success",
            "failed",
            "cancelled",
        ):
            final = detail["status"]
            break
        _time.sleep(0.05)

    assert final is not None, (
        "run never reached a terminal status — dispatch future was "
        "cancelled by wait_for and orch.dispatch() never executed"
    )
    assert final == "succeeded"


@pytest.mark.e2e
def test_list_project_runs_returns_404_for_unknown_project(
    client: TestClient,
) -> None:
    """Regression (Codex M6 review #5): GET /projects/{id}/runs on
    an unknown project must return 404, not 200 with an empty
    page. Without the project_config.get_project guard, a typo or
    deleted project silently returns success."""
    response = client.get(f"/api/v1/projects/{uuid4()}/runs")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "not_found"
    assert response.headers["content-type"].startswith("application/problem+json")


@pytest.mark.e2e
def test_external_loader_with_missing_source_path_fails_loud(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #5): if an external loader's
    source_path is missing, source_fingerprint must RAISE rather
    than return None. Otherwise the idempotency key would fall
    back to params-only, collide with a prior succeeded
    ingestion_run, and silently reuse it — masking the missing-
    file error and leaving lineage stale.

    With the tightened contract, the loader runner surfaces the
    file-missing error before any ingestion-run reuse decision is
    made; the run fails cleanly."""
    pid = str(uuid4())
    bogus_csv = tmp_path / "does_not_exist.csv"
    response = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(bogus_csv),
        headers={"Prefer": "wait=10"},
    )
    assert response.status_code == 202
    body = response.json()
    # The run terminates as failed (the loader's fingerprint raised
    # FileNotFoundError before _open_or_reuse_ingestion_run could
    # decide to reuse).
    assert body["status"] == "failed"

    detail = client.get(f"/api/v1/runs/{body['run_id']}").json()
    assert detail["status"] == "failed"
    failed_tasks = [
        t
        for t in client.get(f"/api/v1/runs/{body['run_id']}/tasks").json()["items"]
        if t["status"] == "failed"
    ]
    assert any("does_not_exist" in (t.get("error") or "") for t in failed_tasks), (
        "expected the failure message to surface the missing source_path"
    )


@pytest.mark.e2e
def test_create_app_from_deployment_honors_reconcile_at_startup_setting(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #6): the production factory must
    forward ``DeploymentConfig.executor.reconcile_orphaned_at_startup``
    to ``create_app``. Without this, multi-worker deployments couldn't
    disable the destructive startup reconciliation pass.

    Drive: seed a backend with an active run, then construct an app
    via ``create_app_from_deployment`` with the setting turned OFF.
    The active run must NOT be reconciled."""
    from datetime import UTC
    from datetime import datetime as _dt

    from ghsci.api import create_app_from_deployment
    from ghsci.settings import (
        CountryReference,
        CRSReference,
        DeploymentConfig,
        ProjectConfig,
        ProjectSources,
        RegionFromBounds,
        SourceSelection,
    )
    from ghsci.storage.duckdb import DuckdbBackend
    from ghsci.storage.ids import ProjectId

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                # Production parity: when uploads_dir is unset the
                # runtime would refuse to start. We don't need
                # the sandbox here (this test seeds runs
                # directly), so opt into unrestricted dev mode
                # explicitly.
                "allow_unrestricted_uploads": True,
            },
            "executor": {"reconcile_orphaned_at_startup": False},
        }
    )

    # Seed a "live" run via a separate backend handle (simulating
    # another worker's in-flight write) and close it BEFORE creating
    # the app — DuckDB is single-writer, so we can't hold both
    # simultaneously, but the run row persists across handles.
    seed_backend = DuckdbBackend(deployment)
    try:
        cfg = ProjectConfig(
            name="x",
            codename="x",
            region=RegionFromBounds(bbox=(0.0, 0.0, 0.2, 0.2)),
            metric_crs=CRSReference(id="EPSG:32633"),
            target_year=2024,
            country=CountryReference(code="IT"),
            sources=ProjectSources(
                population=SourceSelection(
                    loader="ghs_pop_loader", preset="ghs_pop_2023a"
                )
            ),
        )
        pid = ProjectId(uuid4())
        seed_backend.project_config.save_intent(pid, cfg)
        snap = seed_backend.project_config.create_snapshot(
            pid, cfg, source="api", code_version="t"
        )
        live = seed_backend.run.open_run(
            project_id=pid,
            config_snapshot_id=snap.id,
            kind="apply",
            intent_json={},
            scenario_id=None,
            created_by="t",
            code_version="t",
        )
        seed_backend.run.mark_run_running(live.id, started_at=_dt.now(UTC))
    finally:
        seed_backend.close()

    # Now construct the app — reconciliation should NOT fire because
    # the deployment setting is False. The live run stays running.
    app = create_app_from_deployment(deployment)
    try:
        after = app.state.backend.run.get(live.id)
        assert after.status == "running"
        assert after.error is None
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_prepare_marks_run_failed_when_bulk_insert_tasks_raises(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (Codex M6 review #7): if ANY preparation step
    after ``open_run`` raises (DAG construction, task persistence,
    scratch mkdir), the durable run row must be marked ``failed``
    before the exception propagates. Otherwise the run stays
    ``pending``, ``find_in_flight`` blocks subsequent applies, and
    recovery requires a process restart's reconciliation pass.

    This test forces ``bulk_insert_tasks`` to raise — covering the
    DAG-then-persist failure mode that the earlier mkdir-only
    guard didn't address."""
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
    project_pid = ProjectId(uuid4())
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
    backend.project_config.save_intent(project_pid, cfg)
    snap = backend.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(cfg, project_backend)

    # Inject a failure in bulk_insert_tasks AFTER open_run runs.
    original = backend.task.bulk_insert_tasks

    def _exploding_insert(_tasks):  # type: ignore[no-untyped-def]
        raise RuntimeError("simulated DB outage during task persistence")

    monkeypatch.setattr(backend.task, "bulk_insert_tasks", _exploding_insert)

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
    )

    with pytest.raises(RuntimeError, match="simulated DB outage"):
        orch.prepare()

    # Restore so we can read run state cleanly.
    monkeypatch.setattr(backend.task, "bulk_insert_tasks", original)

    runs = backend.run.list_for_project(project_pid)
    assert runs, "open_run should have written a row before the failure"
    failed = runs[0]
    assert failed.status == "failed", (
        f"expected status='failed', got {failed.status!r} — prepare() "
        "left a non-terminal run after a post-open failure"
    )
    assert "simulated DB outage" in (failed.error or "")
    # ``find_in_flight`` must NOT see this run anymore.
    assert backend.run.find_in_flight(project_pid, scenario_id=None) is None


@pytest.mark.e2e
def test_prepare_marks_run_failed_when_scratch_mkdir_raises(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #6): if scratch_dir creation
    fails (full disk, bad path, permission error), the durable run
    row must NOT be left in ``running`` state. Previously, prepare()
    marked the run running BEFORE mkdir, so a mkdir failure
    stranded the run forever and blocked subsequent applies via
    find_in_flight.

    Drive: hand the orchestrator a scratch_root that's an existing
    FILE (not a directory) — mkdir fails with NotADirectoryError.
    The run row must end as ``failed`` with the diagnostic in
    ``error``."""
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
    project_pid = ProjectId(uuid4())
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
    backend.project_config.save_intent(project_pid, cfg)
    snap = backend.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(cfg, project_backend)

    # scratch_root that's actually a FILE → child mkdir(parents=True)
    # tries to create a directory inside a non-directory and fails
    # with NotADirectoryError.
    blocker = tmp_path / "this_is_a_file"
    blocker.write_text("not a directory")

    orch = Orchestrator(
        global_backend=backend,
        project_backend=project_backend,
        project_id=project_pid,
        config_snapshot_id=snap.id,
        scratch_dir=blocker,  # parent is a file, not a directory
        code_version="t",
        loader_classes=args.loader_classes,
        indicator_slugs=args.indicator_slugs,
        sources=args.sources,
        params_by_role=args.params_by_role,
    )

    with pytest.raises((OSError, NotADirectoryError, FileExistsError)):
        orch.prepare()

    # Find the run that prepare() opened (and should have marked
    # failed) by asking the backend for runs in this project.
    runs = backend.run.list_for_project(project_pid)
    # Pick the most recent run (newest-first per repo contract).
    assert runs, "prepare() should have opened a run row before failing"
    failed_run = runs[0]
    assert failed_run.status == "failed", (
        f"expected run status='failed', got {failed_run.status!r} — "
        "prepare() left a strand-able non-terminal run"
    )
    # Error message wraps the underlying OSError under the unified
    # "prepare failed:" prefix (review #7's broader guard).
    assert "prepare failed" in (failed_run.error or "")
    assert "NotADirectoryError" in (failed_run.error or "")


@pytest.mark.e2e
def test_concurrent_applies_create_at_most_one_active_run(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (Codex M6 review #8): the find-then-open window
    must be atomic. Fire many concurrent ``POST /apply`` calls
    against the same project from threads; assert exactly one new
    run was created across all of them.

    The earlier code path used ``find_in_flight`` then later
    ``open_run`` with no transaction between, relying on single-
    process single-event-loop sequential async to keep them
    atomic. Under uvicorn ``--workers > 1`` (or any setup with
    multiple event loops sharing one backend), two concurrent
    calls could both observe "no in-flight" and both create
    runs. The fix is the atomic
    ``RunRepository.open_run_if_none_in_flight`` repository
    method (transaction in DuckDB, lock in memory).

    To force a real race (rather than racing dispatch latency),
    monkeypatch ``Orchestrator.dispatch`` to sleep so the FIRST
    request's run stays in-flight while the others fire. Without
    the slowdown, the population apply terminates in <100ms and
    later requests legitimately see "no in-flight" between waves,
    masking the bug we're protecting against."""
    import concurrent.futures
    import time as _time

    from ghsci.orchestration import Orchestrator

    original_dispatch = Orchestrator.dispatch

    def _slow_dispatch(self):  # type: ignore[no-untyped-def]
        _time.sleep(0.5)
        return original_dispatch(self)

    monkeypatch.setattr(Orchestrator, "dispatch", _slow_dispatch)

    pid = str(uuid4())
    csv = _csv(tmp_path)
    payload = _payload(csv)

    n = 8

    def _fire() -> dict:
        return client.post(f"/api/v1/projects/{pid}/apply", json=payload).json()

    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as pool:
        bodies = list(pool.map(lambda _: _fire(), range(n)))

    # All N concurrent requests must converge on ONE run_id —
    # the first wins ``open_run_if_none_in_flight``, the rest see
    # the in-flight row and return the same id.
    run_ids = {b.get("run_id") for b in bodies if b.get("run_id")}
    assert len(run_ids) == 1, (
        f"expected all concurrent applies to converge on one run_id, "
        f"got {len(run_ids)}: {run_ids}"
    )


@pytest.mark.e2e
def test_unresolvable_config_apply_does_not_strand_a_pending_run(
    client: TestClient,
) -> None:
    """Regression (Codex M6 review #9, finding 1): if
    ``resolve_apply_args`` raises (here: a population source missing
    the required ``source_path``, which v1 rejects), the apply must
    NOT have already opened a durable pending run. Previously the run
    was opened BEFORE resolve, so a 4xx response left the project
    blocked by an in-flight row until startup reconciliation.

    Drive: post a config that fails static validation → expect 400.
    Then check ``find_in_flight`` for the project — must be None (no
    stranded pending row)."""
    pid = str(uuid4())
    payload = {
        "name": "X",
        "codename": "x",
        "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]},
        "metric_crs": {"id": "EPSG:32633"},
        "target_year": 2024,
        "country": {"code": "IT"},
        "sources": {
            "population": {
                "loader": "ghs_pop_loader",
                "preset": "ghs_pop_2023a",
                "params": {},
            }
        },
    }
    response = client.post(f"/api/v1/projects/{pid}/apply", json=payload)
    assert response.status_code == 400
    assert response.json()["code"] == "unresolvable_config"

    # No stranded pending run for this project.
    from ghsci.storage.ids import ProjectId

    backend = client.app.state.backend
    project_pid = ProjectId(uuid4().__class__(pid))
    in_flight = backend.run.find_in_flight(project_pid, scenario_id=None)
    assert in_flight is None, (
        f"unresolvable apply stranded a {in_flight.status if in_flight else '?'} "
        "run; subsequent applies for this project would be blocked"
    )


@pytest.mark.e2e
def test_in_flight_config_conflict_does_not_save_intent_or_snapshot(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #9, finding 2): a 409 conflict
    (different config than what's currently in flight) must NOT
    have already saved the new config's intent OR created a new
    snapshot row. Previously save_intent + create_snapshot ran
    before the hash check, so a rejected request still mutated
    the project's name/codename and added a snapshot.

    Drive: seed a project with config A, mark a run in flight,
    then post config B (different bbox + name + codename). Expect
    409. Verify the project's name + codename are still A's, and
    no new snapshot row exists for B's config_hash."""
    from datetime import UTC, datetime

    from ghsci.storage.ids import ProjectId

    pid = str(uuid4())
    csv = _csv(tmp_path)
    config_a = _payload(csv)

    # Save A + create its snapshot via the normal apply path; let
    # it run to terminal so we can re-open a pending run cleanly.
    save_a = client.post(f"/api/v1/projects/{pid}", json=config_a)
    assert save_a.status_code == 200
    assert save_a.json()["codename"] == "mini"

    backend = client.app.state.backend
    project_pid = ProjectId(uuid4().__class__(pid))
    snap_a = backend.project_config.create_snapshot(
        project_pid, _to_config(config_a), source="api", code_version="t"
    )

    # Seed an in-flight run for snapshot A.
    seeded = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snap_a.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="seed",
        code_version="seed",
    )
    backend.run.mark_run_running(seeded.id, started_at=datetime.now(UTC))

    # Snapshot count for this project before the rejected B request.
    snaps_before = len(backend.project_config.list_snapshots(project_pid))

    # Now post config B with a different bbox (codename/name stay
    # the same — those are immutable post-creation per Codex M6
    # review #27 and the apply path now rejects identity changes
    # with 400 BEFORE the in-flight gate, separate from this test).
    config_b = _payload(csv)
    config_b["region"]["bbox"] = [0.0, 0.0, 0.5, 0.5]
    response = client.post(f"/api/v1/projects/{pid}/apply", json=config_b)
    assert response.status_code == 409
    assert response.json()["code"] == "in_flight_config_conflict"

    # Project's saved intent must NOT have shifted.
    project_record = backend.project_config.get_project(project_pid)
    assert project_record.codename == "mini"
    assert project_record.name == "Mini"

    # No new snapshot row for B's config_hash.
    snaps_after = len(backend.project_config.list_snapshots(project_pid))
    assert snaps_after == snaps_before, (
        f"rejected 409 still created a snapshot row "
        f"(before={snaps_before}, after={snaps_after}) — "
        "config drift on a rejected request"
    )


def _to_config(payload: dict):  # type: ignore[no-untyped-def]
    """Helper: hydrate a JSON payload back into a ProjectConfig
    so we can call repo.create_snapshot directly. Mirrors the
    parse path in api.body."""
    from ghsci.settings import ProjectConfig

    return ProjectConfig.model_validate(payload)


@pytest.mark.e2e
def test_dispatch_crash_marks_run_failed_does_not_strand(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (Codex M6 review #10, finding 2): if dispatch
    raises something the per-task loop didn't catch (e.g. a
    repository write failure during ``mark_task_running``), the
    durable run row must reach ``failed``, not stay ``running``
    forever.

    Drive: monkeypatch ``TaskRepository.mark_task_running`` to
    raise mid-dispatch. The orchestrator's terminal-state guard
    catches it, marks the run failed, and returns the failed row
    instead of crashing the executor future."""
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
    project_pid = ProjectId(uuid4())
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
    backend.project_config.save_intent(project_pid, cfg)
    snap = backend.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(cfg, project_backend)

    # Inject a failure inside _dispatch's task transition path —
    # something the per-task try/except doesn't cover because it's
    # the very first state-changing call.
    def _exploding_mark_running(_tid, **_kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("simulated DB outage during mark_task_running")

    monkeypatch.setattr(backend.task, "mark_task_running", _exploding_mark_running)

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
    )
    orch.prepare()
    final = orch.dispatch()  # MUST NOT RAISE — the guard catches and returns

    assert final.status == "failed", (
        f"dispatch crashed but the run row was left as {final.status!r}; "
        "find_in_flight would block subsequent applies"
    )
    assert "dispatch crashed" in (final.error or "")


@pytest.mark.e2e
def test_terminal_complete_run_failure_does_not_strand_run(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (Codex M6 review #22, finding 2): the terminal
    ``complete_run`` + cleanup block sat outside the dispatch crash
    guard. A repo-write failure on the FINAL state transition left
    the run ``running`` forever, ``find_in_flight`` blocked future
    applies, lineage was silent, and staged paths leaked.

    Drive: monkeypatch ``RunRepository.complete_run`` to raise on
    its first call (the terminal success write), succeed on retry
    (the failed-state recovery write). Assert dispatch returns a
    terminal row, not a stranded ``running`` row."""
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
    project_pid = ProjectId(uuid4())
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
    backend.project_config.save_intent(project_pid, cfg)
    snap = backend.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(cfg, project_backend)

    real_complete_run = backend.run.complete_run
    call_count = {"n": 0}

    def _flaky_complete_run(run_id, **kwargs):  # type: ignore[no-untyped-def]
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise RuntimeError("simulated DB outage on terminal complete_run")
        return real_complete_run(run_id, **kwargs)

    monkeypatch.setattr(backend.run, "complete_run", _flaky_complete_run)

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
    )
    orch.prepare()
    final = orch.dispatch()

    # The first complete_run failed; the recovery write succeeded.
    # The run reaches a terminal status, find_in_flight clears.
    assert final.status in ("failed", "succeeded"), (
        f"complete_run failure left run as {final.status!r}; "
        "find_in_flight would block subsequent applies"
    )
    assert backend.run.find_in_flight(project_pid, scenario_id=None) is None


@pytest.mark.e2e
def test_rejected_concurrent_apply_does_not_drift_project_intent(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #22, finding 1): a request that
    loses the ownership gate must NOT have already rewritten the
    project's saved intent (codename/name) before learning it
    lost. Pre-fix, ``save_intent`` ran in Phase 3 (before the
    atomic gate); a 409 reply could leave the project's current
    intent reflecting the rejected config."""
    from datetime import UTC, datetime

    from ghsci.storage.ids import ProjectId

    backend = client.app.state.backend
    pid = str(uuid4())
    project_pid = ProjectId(uuid4().__class__(pid))
    csv = _csv(tmp_path)

    # Establish project + a terminal run with the canonical config.
    first = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert first.status_code == 202
    original = backend.project_config.get_project(project_pid)

    # Seed a NEW in-flight run with an arbitrary identity (not
    # matching anything the API would compute), so the next apply
    # request loses on the ownership gate.
    snap = backend.project_config.list_snapshots(project_pid)[0]
    seeded = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={"source": "race", "identity_hash": "sentinel-other"},
        scenario_id=None,
        created_by="seed",
        code_version="seed",
    )
    backend.run.mark_run_running(seeded.id, started_at=datetime.now(UTC))

    # Loser request: SAME project_id, DIFFERENT bbox (codename/name
    # stay unchanged — those are immutable post-creation per Codex
    # M6 review #27 and would 400-reject before the in-flight gate
    # even fires. We exercise the in-flight gate's drift surface
    # via a benign mutable-field difference.).
    drifted_payload = _payload(csv)
    drifted_payload["region"]["bbox"] = [0.0, 0.0, 0.5, 0.5]
    response = client.post(f"/api/v1/projects/{pid}/apply", json=drifted_payload)
    assert response.status_code == 409, response.text

    # The rejected request MUST NOT have rewritten codename/name.
    after = backend.project_config.get_project(project_pid)
    assert after.codename == original.codename
    assert after.name == original.name


@pytest.mark.e2e
def test_prepare_mark_running_failure_does_not_strand_run(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression (Codex M6 review #21): ``prepare()`` used to wrap
    DAG construction, task insertion, and scratch mkdir in its
    failure guard, but the subsequent ``mark_run_running`` call
    sat OUTSIDE the guard. A transient repo write failure on that
    transition would leave the run ``pending``, ``find_in_flight``
    would keep treating it as active, and the project would block
    until startup reconciliation.

    Drive: monkeypatch ``RunRepository.mark_run_running`` to raise.
    Assert prepare() raises (correct), the run row was marked
    failed, and ``find_in_flight`` returns None."""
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
    project_pid = ProjectId(uuid4())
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
    backend.project_config.save_intent(project_pid, cfg)
    snap = backend.project_config.create_snapshot(
        project_pid, cfg, source="api", code_version="t"
    )
    project_backend = backend.open_project_backend(project_pid)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    args = resolve_apply_args(cfg, project_backend)

    real_mark_running = backend.run.mark_run_running

    def _exploding_mark_run_running(run_id, **kwargs):  # type: ignore[no-untyped-def]
        raise RuntimeError("simulated DB outage during mark_run_running")

    monkeypatch.setattr(backend.run, "mark_run_running", _exploding_mark_run_running)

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
    )
    with pytest.raises(RuntimeError, match="simulated DB outage"):
        orch.prepare()

    # Restore so we can read state through the repo.
    monkeypatch.setattr(backend.run, "mark_run_running", real_mark_running)

    # The run was marked failed by the prepare guard — not stranded.
    in_flight = backend.run.find_in_flight(project_pid, scenario_id=None)
    assert in_flight is None, (
        f"prepare's mark_run_running failure left run {in_flight} stranded "
        "in pending/running; find_in_flight would block the next apply"
    )


@pytest.mark.e2e
def test_uploads_dir_sandbox_rejects_source_path_outside_root(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #11, finding 2): when
    ``DeploymentConfig.storage.uploads_dir`` is set, source paths
    that resolve outside that root are rejected with 400
    ``unresolvable_config``. Symlink escape is also rejected. When
    the setting is None (dev / tests), no validation runs."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    inside = uploads / "ok.csv"
    inside.write_text("cell_record_ref,population\ncell_0_0,100\n")

    outside = tmp_path / "outside.csv"
    outside.write_text("cell_record_ref,population\ncell_0_0,999\n")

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

        # source_path OUTSIDE uploads_dir → 400.
        bad = client.post(
            f"/api/v1/projects/{pid}/apply",
            json=_payload(outside),
        )
        assert bad.status_code == 400
        assert bad.json()["code"] == "unresolvable_config"
        assert "outside the configured uploads" in bad.json()["detail"]

        # source_path INSIDE uploads_dir → resolves and dispatches
        # (the dispatch may itself fail because the CSV is minimal
        # — but at least the sandbox check passed).
        good = client.post(
            f"/api/v1/projects/{pid}/apply",
            json=_payload(inside),
            headers={"Prefer": "wait=10"},
        )
        # Either succeeds or fails downstream — must NOT be 400
        # for the sandbox reason.
        assert good.status_code == 202

        # Symlink (even one targeting an inside-the-sandbox file)
        # is refused outright. Codex M6 review #12 caught the
        # validate-then-read TOCTOU: any symlink pointing into the
        # sandbox could be swapped to point outside between the
        # validation and the loader's later read.
        sneaky = uploads / "sneaky.csv"
        sneaky.symlink_to(outside)
        sym_resp = client.post(
            f"/api/v1/projects/{pid}/apply",
            json=_payload(sneaky),
        )
        assert sym_resp.status_code == 400
        assert "symlink" in sym_resp.json()["detail"].lower()
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_uploads_dir_sandbox_resists_symlink_toctou_swap(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #12): an attacker who can write
    inside ``uploads_dir`` could previously stage a symlink that
    points to an inside-the-sandbox target during validation, then
    swap it to point outside before the loader reads. The fix
    refuses ALL symlinks in source_path, period.

    Drive: place a symlink inside uploads_dir pointing to an
    inside file. Even though the resolved target is inside the
    sandbox at validation time, the request is rejected. (Without
    the symlink-refusal, the test would need a real swap during a
    race, which is timing-fragile; rejecting all symlinks closes
    the entire window.)"""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    inside = uploads / "real.csv"
    inside.write_text("cell_record_ref,population\ncell_0_0,100\n")
    link = uploads / "link.csv"
    link.symlink_to(inside)  # points INSIDE — would have passed prior check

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
        response = client.post(f"/api/v1/projects/{uuid4()}/apply", json=_payload(link))
        assert response.status_code == 400, response.text
        body = response.json()
        assert body["code"] == "unresolvable_config"
        assert "symlink" in body["detail"].lower()
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_rejected_apply_does_not_create_orphan_project_db(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #13, finding 2): a rejected
    apply (here: a population source missing ``source_path`` → 400)
    used to call ``open_project_backend`` BEFORE ``save_intent``,
    creating a per-project DB file with v1 migrations applied even
    though no project row was ever recorded. Mass spam with random
    UUIDs could exhaust disk/inodes.

    With the fix, static validation runs FIRST. A rejected request
    returns 400 with no project DB created and no project row in
    the global tier."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "projects"),
                # Explicit dev-mode opt-in — production deployments
                # MUST set uploads_dir, but this test is verifying
                # the orphan-DB property unrelated to the sandbox.
                "allow_unrestricted_uploads": True,
            },
        }
    )
    app = create_app_from_deployment(deployment)
    try:
        client = TestClient(app)
        bogus_pid = str(uuid4())

        # Population source missing source_path → 400
        # unresolvable_config; static validation rejects before any
        # backend mutation.
        response = client.post(
            f"/api/v1/projects/{bogus_pid}/apply",
            json={
                "name": "X",
                "codename": "x",
                "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]},
                "metric_crs": {"id": "EPSG:32633"},
                "target_year": 2024,
                "country": {"code": "IT"},
                "sources": {
                    "population": {
                        "loader": "ghs_pop_loader",
                        "preset": "ghs_pop_2023a",
                        "params": {},
                    }
                },
            },
        )
        assert response.status_code == 400

        # No project DB created on disk.
        project_dir = tmp_path / "projects" / bogus_pid
        assert not project_dir.exists(), (
            f"rejected apply created an orphan project DB at "
            f"{project_dir!s}; static validation should have refused "
            "before open_project_backend"
        )
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_uploads_dir_changed_content_does_not_replay_in_flight_run(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #14): under ``uploads_dir``, two
    requests with the SAME ``source_path`` but DIFFERENT file
    bytes used to collide on the pre-staging config_hash. The
    second request would replay the first's in-flight run even
    though the data underneath had changed. The fix folds the
    staged file's SHA-256 into the apply identity so the in-flight
    comparison rejects a content change with 409.

    Drive deterministically: seed an in-flight run with a known
    identity_hash matching content A, then post with content B and
    assert 409."""
    from datetime import UTC
    from datetime import datetime as _dt

    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.ids import ProjectId

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    csv = uploads / "pop.csv"
    csv.write_text(
        "cell_record_ref,population\n"
        "cell_0_0,100\ncell_0_1,200\ncell_1_0,300\ncell_1_1,400\n"
    )

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                "uploads_dir": str(uploads),
            },
            # Disable startup reconciliation so the seeded run
            # stays in-flight when we re-open the app for the
            # second post.
            "executor": {"reconcile_orphaned_at_startup": False},
            # Production parity: when uploads_dir is unset the
            # runtime would refuse to start. We don't need the
            # sandbox here (this test seeds runs directly), so
            # opt into unrestricted dev mode explicitly.
        }
    )
    app = create_app_from_deployment(deployment)
    try:
        client = TestClient(app)
        pid = str(uuid4())
        # First apply creates the project + snapshot + run, lets
        # dispatch run synchronously to terminal so we have stable
        # state to seed against.
        first = client.post(
            f"/api/v1/projects/{pid}/apply",
            json=_payload(csv),
            headers={"Prefer": "wait=10"},
        )
        assert first.status_code == 202

        # Seed an in-flight run for the SAME project + snapshot.
        # ``intent_json`` carries the identity_hash of the FIRST
        # apply's content (snapshot of the first staged file).
        backend = app.state.backend
        project_pid = ProjectId(uuid4().__class__(pid))
        snap = backend.project_config.list_snapshots(project_pid)[0]
        # Recover content hash for the file as-it-was: read it
        # again now (test wrote it once and hasn't modified).
        import hashlib as _h

        content_hash = _h.sha256(csv.read_bytes()).hexdigest()
        original_identity = _h.sha256(
            f"{snap.config_hash}|{content_hash}".encode()
        ).hexdigest()
        seeded = backend.run.open_run(
            project_id=project_pid,
            config_snapshot_id=snap.id,
            kind="apply",
            intent_json={"source": "test", "identity_hash": original_identity},
            scenario_id=None,
            created_by="seed",
            code_version="seed",
        )
        backend.run.mark_run_running(seeded.id, started_at=_dt.now(UTC))

        # Rewrite the SAME path with different bytes.
        csv.write_text(
            "cell_record_ref,population\n"
            "cell_0_0,9999\ncell_0_1,9999\ncell_1_0,9999\ncell_1_1,9999\n"
        )
        # Second apply: same config, different content → 409
        # because the staged file's hash differs from the seeded
        # in-flight run's identity_hash.
        second = client.post(f"/api/v1/projects/{pid}/apply", json=_payload(csv))
        assert second.status_code == 409
        body = second.json()
        assert body["code"] == "in_flight_config_conflict"
        assert body["context"]["in_flight_run_id"] == str(seeded.id)
        # The two identity hashes differ — the diagnostic surfaces
        # that fact.
        assert (
            body["context"]["request_config_hash"]
            != body["context"]["in_flight_config_hash"]
        )
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_create_app_from_deployment_refuses_default_uploads(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #15): default deployment with
    no ``uploads_dir`` and no explicit
    ``allow_unrestricted_uploads`` opt-in must FAIL at startup,
    not silently expose unsandboxed source paths."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                # uploads_dir intentionally unset, allow flag default False
            },
        }
    )
    with pytest.raises(ValueError, match="uploads_dir is required"):
        create_app_from_deployment(deployment)


@pytest.mark.e2e
def test_in_flight_replay_does_not_leak_staged_copies(tmp_path: Path) -> None:
    """Regression (Codex M6 review #15): repeated POST /apply
    against the same in-flight run must NOT pile staged copies
    in ``staging_dir`` (one per retry would let a slow client
    fill disk under normal retry behavior). The handler unlinks
    the staged copy on the in-flight replay path before returning
    the existing run."""
    from datetime import UTC
    from datetime import datetime as _dt

    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.ids import ProjectId

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    csv = uploads / "pop.csv"
    csv.write_text("cell_record_ref,population\ncell_0_0,100\n")

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                "uploads_dir": str(uploads),
            },
            "executor": {"reconcile_orphaned_at_startup": False},
        }
    )
    app = create_app_from_deployment(deployment)
    try:
        client = TestClient(app)
        pid = str(uuid4())

        # Drive the first apply to a known terminal state, then
        # seed a fresh in-flight run so we have a stable target.
        first = client.post(
            f"/api/v1/projects/{pid}/apply",
            json=_payload(csv),
            headers={"Prefer": "wait=10"},
        )
        assert first.status_code == 202

        backend = app.state.backend
        project_pid = ProjectId(uuid4().__class__(pid))
        snap = backend.project_config.list_snapshots(project_pid)[0]
        import hashlib as _h

        content_hash = _h.sha256(csv.read_bytes()).hexdigest()
        identity = _h.sha256(f"{snap.config_hash}|{content_hash}".encode()).hexdigest()
        seeded = backend.run.open_run(
            project_id=project_pid,
            config_snapshot_id=snap.id,
            kind="apply",
            intent_json={"source": "test", "identity_hash": identity},
            scenario_id=None,
            created_by="seed",
            code_version="seed",
        )
        backend.run.mark_run_running(seeded.id, started_at=_dt.now(UTC))

        # Count staged files BEFORE the retry burst.
        staging_root = tmp_path / "staging"
        staging_root.mkdir(exist_ok=True)
        before = sorted(staging_root.iterdir())

        # Issue 5 retries against the in-flight run. Each request
        # restages the file (computes content hash) and returns
        # the existing run. The staged copies should NOT pile up.
        for _ in range(5):
            r = client.post(f"/api/v1/projects/{pid}/apply", json=_payload(csv))
            assert r.status_code == 202
            assert r.json()["run_id"] == str(seeded.id)

        after = sorted(staging_root.iterdir())
        # Allow a small headroom for the first apply's staged
        # file (which legitimately belongs to that run) — assert
        # we didn't add 5 new stragglers.
        assert len(after) - len(before) <= 1, (
            f"in-flight replay leaked staged copies: before={len(before)} "
            f"after={len(after)} ({[p.name for p in after]})"
        )
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_owner_path_does_not_leak_staged_copies_per_run(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #16): on the OWNER path
    (request opened a fresh run), the orchestrator must unlink
    the staged copy when dispatch reaches terminal status.
    Otherwise every successful apply leaves a staged file on
    disk, filling ``data_dir/staging`` over time."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    csv = uploads / "pop.csv"
    csv.write_text(
        "cell_record_ref,population\n"
        "cell_0_0,100\ncell_0_1,200\ncell_1_0,300\ncell_1_1,400\n"
    )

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
        staging_root = tmp_path / "staging"

        # Drive 3 successful applies against fresh project ids.
        # Each opens a fresh run (no in-flight conflict). After
        # each terminal dispatch, the staged copy must be gone.
        # ``codename`` has a UNIQUE constraint, so vary it per
        # iteration.
        for i in range(3):
            pid = str(uuid4())
            payload = _payload(csv)
            payload["codename"] = f"proj-{i}"
            payload["name"] = f"Project {i}"
            response = client.post(
                f"/api/v1/projects/{pid}/apply",
                json=payload,
                headers={"Prefer": "wait=10"},
            )
            assert response.status_code == 202

        # All staged copies should be unlinked. The directory
        # itself may still exist (created at first stage); allow
        # zero remaining staged files. (Some other run-id-prefixed
        # files might exist from earlier-in-test setup, but with
        # this fresh deployment under tmp_path there should be
        # nothing.)
        if staging_root.exists():
            stragglers = sorted(
                p.name for p in staging_root.iterdir() if p.name.startswith("staged_")
            )
            assert stragglers == [], (
                f"owner-path applies leaked staged copies: {stragglers}"
            )
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_uploads_dir_sandbox_rejects_symlinked_parent_directory(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #17): leaf-only NOFOLLOW left
    parent directories vulnerable. A writable parent under
    ``uploads_dir`` could be replaced with a symlink that
    redirects the staged read outside the sandbox.

    Drive: place a symlinked subdirectory under ``uploads_dir``
    that points to an external location; the candidate walks
    through that symlink. The sandbox refuses ALL symlinks on
    the path, so the request is rejected with 400 and a
    "symlink" diagnostic — even though the target file exists
    and the operator never realized the symlink had been
    swapped."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    # An "external" directory and target file outside uploads_dir.
    external = tmp_path / "external"
    external.mkdir()
    target = external / "secret.csv"
    target.write_text("cell_record_ref,population\ncell_0_0,42\n")
    # Place a symlink under uploads_dir pointing to the external
    # directory. The candidate path walks through this symlink.
    sub = uploads / "sub"
    sub.symlink_to(external)
    candidate = sub / "secret.csv"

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
        response = client.post(
            f"/api/v1/projects/{uuid4()}/apply",
            json=_payload(candidate),
        )
        assert response.status_code == 400, response.text
        body = response.json()
        assert body["code"] == "unresolvable_config"
        assert "symlink" in body["detail"].lower()
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_uploads_dir_sandbox_rejects_parent_traversal_in_source_path(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #26, CRITICAL): ``Path.relative_to``
    is purely lexical, so ``/uploads/../outside.csv`` was accepted as
    relative parts ``('..', 'outside.csv')`` — the subsequent
    openat-walk would then ``os.open('..', dir_fd=uploads_fd)``,
    escape the sandbox, and stage a file outside ``uploads_dir``.

    Verifies multiple traversal variants are all rejected with 400."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    # Plant a target OUTSIDE uploads_dir that the traversal would
    # otherwise reach.
    outside = tmp_path / "outside.csv"
    outside.write_text("cell_record_ref,population\ncell_0_0,42\n")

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
        for traversal in [
            uploads / ".." / "outside.csv",
            uploads / "sub" / ".." / ".." / "outside.csv",
            uploads / "." / ".." / "outside.csv",
        ]:
            response = client.post(
                f"/api/v1/projects/{uuid4()}/apply",
                json=_payload(traversal),
            )
            assert response.status_code == 400, (
                f"traversal {traversal!s} not rejected: {response.text}"
            )
            body = response.json()
            assert body["code"] == "unresolvable_config"
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_uploads_dir_sandbox_rejects_directory_source_path(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #23): a directory under
    ``uploads_dir`` used to slip past the leaf NOFOLLOW open and
    fstat sizing, only failing on the read loop with a 500 — and
    the staged tempfile created up-front leaked. The sandbox now
    refuses non-regular files (S_ISREG check) BEFORE the staged
    file is created, surfacing 400 ``unresolvable_config``.

    Verifies both the 400 surface AND that no staged file is left
    behind in ``staging_dir``."""
    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    # A directory under uploads_dir — the candidate "source path".
    bad = uploads / "not_a_file"
    bad.mkdir()
    staging = tmp_path / "staging"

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
        response = client.post(
            f"/api/v1/projects/{uuid4()}/apply",
            json=_payload(bad),
        )
        assert response.status_code == 400, response.text
        body = response.json()
        assert body["code"] == "unresolvable_config"
        assert "regular file" in body["detail"].lower()

        # No staged tempfile leaked into the staging directory.
        if staging.exists():
            leaked = list(staging.glob("staged_*"))
            assert leaked == [], f"staged temp leaked: {leaked}"
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_rejected_concurrent_apply_does_not_mutate_project_db(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #20): a request that loses the
    ``open_run_if_none_in_flight`` race must NOT have already
    opened the project backend, synced the indicator catalog, or
    upserted feature_type/data_source rows. Pre-fix, all three
    happened BEFORE the atomic ownership gate, so a 409 reply
    still left durable per-project state corresponding to no
    accepted run."""
    from datetime import UTC, datetime

    from ghsci.storage.ids import ProjectId

    backend = client.app.state.backend
    pid = str(uuid4())
    project_pid = ProjectId(uuid4().__class__(pid))
    csv = _csv(tmp_path)

    # First apply creates project + snapshot + a terminal run.
    first = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert first.status_code == 202
    # The accepted apply legitimately opened the project backend.
    assert project_pid in backend._project_backends
    # Snapshot from the legitimate apply.
    snap = backend.project_config.list_snapshots(project_pid)[0]

    # Discard the cached project backend so we can prove the
    # rejected request below does NOT recreate it.
    del backend._project_backends[project_pid]

    # Seed a NEW in-flight run with a DIFFERENT identity hash, so
    # the next apply request loses the race AND gets a 409
    # (different identity → conflict path, not replay).
    seeded = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={"source": "race", "identity_hash": "different-identity"},
        scenario_id=None,
        created_by="seed",
        code_version="seed",
    )
    backend.run.mark_run_running(seeded.id, started_at=datetime.now(UTC))

    # Second apply: same payload as the first, distinct identity
    # from the seeded in-flight row → 409 in_flight_config_conflict.
    response = client.post(f"/api/v1/projects/{pid}/apply", json=_payload(csv))
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "in_flight_config_conflict"

    # The rejected request MUST NOT have opened the project backend
    # (no indicator_catalog.sync, no feature_type upsert, no
    # data_source register). Pre-fix, all three happened above the
    # ownership gate.
    assert project_pid not in backend._project_backends, (
        "rejected concurrent apply opened the project backend, "
        "leaking per-project mutations on the 409 path"
    )


@pytest.mark.e2e
def test_rename_request_rejected_400_before_any_db_mutation(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #27): codename/name are immutable
    post-creation in v1 (DuckDB v1.x blocks UPDATE on FK-referenced
    parents; architecture treats them as identity). A request that
    tries to rename an existing project used to silently pass
    Phase 2, open a snapshot+run via open_apply_atomic, and then
    fail in Phase 5's save_intent — stranding a run that would
    never dispatch successfully on retry.

    The API now rejects rename attempts up-front with 400 before
    any DB mutation."""
    from ghsci.storage.ids import ProjectId

    backend = client.app.state.backend
    pid = str(uuid4())
    project_pid = ProjectId(uuid4().__class__(pid))
    csv = _csv(tmp_path)

    first = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert first.status_code == 202
    snaps_before = len(backend.project_config.list_snapshots(project_pid))
    runs_before = len(backend.run.list_for_project(project_pid))

    # Rename attempt: same content, DIFFERENT codename/name.
    rename = _payload(csv)
    rename["codename"] = "renamed"
    rename["name"] = "Renamed"
    response = client.post(f"/api/v1/projects/{pid}/apply", json=rename)
    assert response.status_code == 400, response.text
    body = response.json()
    assert body["code"] == "unresolvable_config"
    assert "immutable" in body["detail"].lower()

    # No new snapshot or run was opened by the rejected request.
    snaps_after = len(backend.project_config.list_snapshots(project_pid))
    runs_after = len(backend.run.list_for_project(project_pid))
    assert snaps_after == snaps_before, (
        f"rejected rename inserted snapshot: {snaps_before} -> {snaps_after}"
    )
    assert runs_after == runs_before, (
        f"rejected rename opened run: {runs_before} -> {runs_after}"
    )

    # Project identity unchanged.
    project_record = backend.project_config.get_project(project_pid)
    assert project_record.codename == "mini"
    assert project_record.name == "Mini"


@pytest.mark.e2e
def test_concurrent_first_apply_only_one_winner_writes_project_intent(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #25, finding 2): under
    concurrent first applies for the SAME ``project_id``, only
    the gate winner may write the project row. Pre-fix, the API
    did ``save_intent`` BEFORE the atomic gate when the project
    didn't yet exist, so a loser could have already inserted
    (and then lose, returning 409) — leaving project intent
    inconsistent with the accepted snapshot/run history.

    Drive: spawn N threads racing into ``open_apply_atomic`` with
    DIFFERENT codename/name configs against a brand-new project_id.
    Exactly one must report ``was_opened=True``; the persisted
    project row must reflect the winner's codename/name."""
    import threading

    from ghsci.settings import (
        CountryReference,
        CRSReference,
        ProjectConfig,
        ProjectSources,
        RegionFromBounds,
        SourceSelection,
    )
    from ghsci.storage.ids import ProjectId
    from ghsci.storage.memory import MemoryBackend

    backend = MemoryBackend()
    project_pid = ProjectId(uuid4())
    csv = tmp_path / "pop.csv"
    csv.write_text("cell_record_ref,population\ncell_0_0,1\n")

    def _cfg(codename: str, name: str) -> ProjectConfig:
        return ProjectConfig(
            name=name,
            codename=codename,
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

    n = 8
    barrier = threading.Barrier(n)
    results: list[tuple[str, bool]] = []
    results_lock = threading.Lock()

    def _race(idx: int) -> None:
        cfg = _cfg(codename=f"r{idx}", name=f"R{idx}")
        barrier.wait()
        _, _, was_opened = backend.open_apply_atomic(
            project_pid,
            cfg,
            intent_json={"source": "test", "identity_hash": f"id-{idx}"},
            scenario_id=None,
            created_by="test",
            code_version="t",
            trace_context=None,
        )
        with results_lock:
            results.append((cfg.codename, was_opened))

    threads = [threading.Thread(target=_race, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert all(not t.is_alive() for t in threads), "open_apply_atomic deadlocked"

    winners = [c for (c, won) in results if won]
    assert len(winners) == 1, f"expected exactly one winner, got {winners}"
    winner_codename = winners[0]

    persisted = backend.project_config.get_project(project_pid)
    assert persisted.codename == winner_codename, (
        f"project intent does not match the gate winner: "
        f"persisted={persisted.codename!r} winner={winner_codename!r}"
    )


@pytest.mark.e2e
def test_open_apply_atomic_winner_path_does_not_deadlock(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #24): the winner path calls
    ``self.run.open_run`` from inside ``self.run._lock``. With a
    plain ``threading.Lock`` and any future re-entry on that lock
    the call would block forever. ``RLock`` keeps the path safe
    against drift.

    Drive: call ``open_apply_atomic`` directly from the main
    thread with a watchdog timer. If the call ever takes more
    than a couple of seconds we fail loud rather than waiting
    for the test runner timeout."""
    import threading

    from ghsci.settings import (
        CountryReference,
        CRSReference,
        ProjectConfig,
        ProjectSources,
        RegionFromBounds,
        SourceSelection,
    )
    from ghsci.storage.ids import ProjectId
    from ghsci.storage.memory import MemoryBackend

    backend = MemoryBackend()
    project_pid = ProjectId(uuid4())
    csv = tmp_path / "pop.csv"
    csv.write_text("cell_record_ref,population\ncell_0_0,1\n")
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
    backend.project_config.save_intent(project_pid, cfg)

    result: dict[str, object] = {}

    def _winner_call() -> None:
        run_row, snapshot, was_opened = backend.open_apply_atomic(
            project_pid,
            cfg,
            intent_json={"source": "test", "identity_hash": "h"},
            scenario_id=None,
            created_by="test",
            code_version="t",
            trace_context=None,
        )
        result["was_opened"] = was_opened
        result["run_id"] = run_row.id
        result["snapshot_id"] = snapshot.id

    t = threading.Thread(target=_winner_call)
    t.start()
    t.join(timeout=2.0)
    assert not t.is_alive(), "open_apply_atomic deadlocked on the winner path"
    assert result.get("was_opened") is True
    assert result.get("run_id") is not None
    assert result.get("snapshot_id") is not None


@pytest.mark.e2e
def test_rejected_concurrent_apply_does_not_persist_snapshot(
    client: TestClient, tmp_path: Path
) -> None:
    """Regression (Codex M6 review #23): a request that loses the
    ownership gate must NOT have already inserted a snapshot for
    the rejected config. Pre-fix, ``create_snapshot`` ran in
    Phase 3 (before the atomic gate); a 409 reply still polluted
    snapshot history with rejected configs and consumed
    ``config_version`` unboundedly under repeated races."""
    from datetime import UTC, datetime

    from ghsci.storage.ids import ProjectId

    backend = client.app.state.backend
    pid = str(uuid4())
    project_pid = ProjectId(uuid4().__class__(pid))
    csv = _csv(tmp_path)

    first = client.post(
        f"/api/v1/projects/{pid}/apply",
        json=_payload(csv),
        headers={"Prefer": "wait=10"},
    )
    assert first.status_code == 202
    snapshots_before = backend.project_config.list_snapshots(project_pid)
    assert len(snapshots_before) == 1

    seeded = backend.run.open_run(
        project_id=project_pid,
        config_snapshot_id=snapshots_before[0].id,
        kind="apply",
        intent_json={"source": "race", "identity_hash": "sentinel-other"},
        scenario_id=None,
        created_by="seed",
        code_version="seed",
    )
    backend.run.mark_run_running(seeded.id, started_at=datetime.now(UTC))

    # Loser request: SAME project_id, DIFFERENT config (different
    # bbox → different config_hash → would be a NEW snapshot row).
    drifted_payload = _payload(csv)
    drifted_payload["region"] = {"kind": "bounds", "bbox": [0.0, 0.0, 0.5, 0.5]}
    response = client.post(f"/api/v1/projects/{pid}/apply", json=drifted_payload)
    assert response.status_code == 409, response.text

    snapshots_after = backend.project_config.list_snapshots(project_pid)
    assert len(snapshots_after) == len(snapshots_before), (
        f"rejected concurrent apply persisted a snapshot it didn't own: "
        f"{len(snapshots_before)} -> {len(snapshots_after)}"
    )


@pytest.mark.e2e
def test_in_flight_run_without_identity_hash_does_not_match(
    tmp_path: Path,
) -> None:
    """Regression (Codex M6 review #19): the in-flight identity check
    used to fall back to ``existing_snap.config_hash`` when
    ``intent_json.identity_hash`` was missing. Under ``uploads_dir``,
    ``request_identity = sha256(config_hash | content_sha256)`` —
    so the fallback would compare two incompatible shapes and
    spuriously hit either replay or 409 paths.

    With the fix, a missing ``identity_hash`` deliberately fails to
    match, surfacing 409. Per CLAUDE.md ("no backwards compatibility,
    no version skew") this is the intended strict behavior — every
    API-opened run sets the field, so a missing value can only come
    from a non-API direct repository caller whose identity we
    cannot reconstruct."""
    from datetime import UTC
    from datetime import datetime as _dt

    from ghsci.api import create_app_from_deployment
    from ghsci.settings import DeploymentConfig
    from ghsci.storage.ids import ProjectId

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    csv = uploads / "pop.csv"
    csv.write_text(
        "cell_record_ref,population\n"
        "cell_0_0,100\ncell_0_1,200\ncell_1_0,300\ncell_1_1,400\n"
    )

    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "global_db_path": str(tmp_path / "g.duckdb"),
                "project_db_dir": str(tmp_path / "p"),
                "uploads_dir": str(uploads),
            },
            "executor": {"reconcile_orphaned_at_startup": False},
        }
    )
    app = create_app_from_deployment(deployment)
    try:
        client = TestClient(app)
        pid = str(uuid4())
        # First apply creates project + snapshot + a terminal run.
        first = client.post(
            f"/api/v1/projects/{pid}/apply",
            json=_payload(csv),
            headers={"Prefer": "wait=10"},
        )
        assert first.status_code == 202, first.text

        backend = app.state.backend
        project_pid = ProjectId(uuid4().__class__(pid))
        snap = backend.project_config.list_snapshots(project_pid)[0]
        # Seed a NEW in-flight run whose intent_json deliberately
        # omits identity_hash (simulates a non-API direct caller).
        seeded = backend.run.open_run(
            project_id=project_pid,
            config_snapshot_id=snap.id,
            kind="apply",
            intent_json={"source": "non-api"},
            scenario_id=None,
            created_by="seed",
            code_version="seed",
        )
        backend.run.mark_run_running(seeded.id, started_at=_dt.now(UTC))

        # The API call MUST NOT silently replay against this row.
        # Pre-fix it would have fallen back to existing_snap.config_hash
        # and (under uploads_dir) compared incompatible shapes.
        response = client.post(f"/api/v1/projects/{pid}/apply", json=_payload(csv))
        assert response.status_code == 409, response.text
        body = response.json()
        assert body["code"] == "in_flight_config_conflict"
        assert body["context"]["in_flight_run_id"] == str(seeded.id)
    finally:
        app.state.backend.close()


@pytest.mark.e2e
def test_apply_with_unresolvable_config_returns_400_problem_json(
    client: TestClient,
) -> None:
    """A config that fails static validation (here: a population
    source missing the required ``source_path``) maps to RFC 9457 400
    ``unresolvable_config`` so the frontend can surface a "not yet
    supported" / "fix your config" UX."""
    pid = str(uuid4())
    payload = {
        "name": "X",
        "codename": "x",
        "region": {"kind": "bounds", "bbox": [0.0, 0.0, 1.0, 1.0]},
        "metric_crs": {"id": "EPSG:32633"},
        "target_year": 2024,
        "country": {"code": "IT"},
        "sources": {
            "population": {
                "loader": "ghs_pop_loader",
                "preset": "ghs_pop_2023a",
                "params": {},
            }
        },
    }
    response = client.post(f"/api/v1/projects/{pid}/apply", json=payload)
    assert response.status_code == 400
    body = response.json()
    assert body["code"] == "unresolvable_config"
    assert response.headers["content-type"].startswith("application/problem+json")
