"""Tier 4 — sequential orchestrator (M6 slice 1).

Per ``12_ORCHESTRATION.md`` "Run model" + "Task model": apply runs
materialize a typed run + task DAG in the global orchestration DB.
The slice-1 ``Orchestrator`` walks the DAG sequentially through the
existing ``LoaderRunner`` + ``IndicatorWorker`` runtime.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.orchestration import Orchestrator
from ghsci.settings import (
    CountryReference,
    CRSReference,
    ProjectConfig,
    ProjectSources,
    RegionFromBounds,
    SourceSelection,
)
from ghsci.storage.ids import ProjectId


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def backends(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    if request.param == "memory":
        from ghsci.storage.memory import MemoryBackend

        global_backend: Any = MemoryBackend()
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        ddb = DuckdbBackend(deployment)
        try:
            project_backend = ddb.open_project_backend(project_id)
            yield ddb, project_backend, project_id
        finally:
            ddb.close()


def _project_config() -> ProjectConfig:
    return ProjectConfig(
        name="orchestrator test",
        codename="orch-test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        metric_crs=CRSReference(id="EPSG:32633"),
        target_year=2024,
        country=CountryReference(code="IT"),
        sources=ProjectSources(
            population=SourceSelection(
                loader="ghs_pop_loader",
                preset="ghs_pop_2023a",
                params={"year": 2020},
            ),
        ),
    )


def _seed_project_backend(backend: Any) -> dict[str, Any]:
    region_ftype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    grid_ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid Cell", geometry_family="polygon"
    )
    citation = {
        "title": "x",
        "attribution": "x",
        "license": "CC0-1.0",
        "citations": ["x"],
    }
    region_src = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="region",
        loader="region",
        upstream_version="v1",
        preset_id=None,
        citation=citation,
    )
    raster_grid_src = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    return {
        "region_ftype": region_ftype.id,
        "grid_ftype": grid_ftype.id,
        "region_src": region_src.id,
        "raster_grid_src": raster_grid_src.id,
    }


def _write_synthetic_raster(tmp_path: Path) -> Path:
    """Tiny COG-passing raster for orchestrator tests."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_origin

    path = tmp_path / "pop.tif"
    transform = from_origin(0.0, 1.0, 0.05, 0.05)
    profile = {
        "driver": "GTiff",
        "height": 20,
        "width": 20,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:4326",
        "transform": transform,
    }
    pixels = (np.arange(400, dtype="float32") + 1.0).reshape(20, 20)
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(pixels, 1)
    return path


@pytest.mark.integration
def test_orchestrator_runs_apply_end_to_end(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Full apply through the orchestrator: open run → build DAG →
    persist tasks → dispatch loaders → dispatch indicator → mark
    everything succeeded."""
    global_backend, project_backend, project_id = backends

    snapshot = global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    assert snapshot.id == project_id

    seeded = _seed_project_backend(project_backend)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    raster = _write_synthetic_raster(tmp_path)

    orch = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=[RegionLoader, RasterGridLoader],
        indicator_slugs=["population_per_sqkm"],
        sources={
            "region": seeded["region_src"],
            "raster_grid": seeded["raster_grid_src"],
        },
        params_by_role={
            "region": {
                "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                "feature_type_id": str(seeded["region_ftype"]),
            },
            "raster_grid": {
                "feature_type_id": str(seeded["grid_ftype"]),
                "source_path": str(raster),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
            },
        },
    )

    final = orch.run()

    # Run terminal status
    assert final.status == "succeeded"
    assert final.completed_at is not None
    assert final.started_at is not None
    assert final.kind == "apply"

    # Tasks: 2 loaders (region + raster_grid) + 1 indicator, all
    # succeeded with proper cross-DB ids recorded. Reduced from the
    # legacy 3-loader chain (Region + Grid + GhsPop) — the raster
    # IS the grid, no separate GridLoader needed.
    tasks = global_backend.task.list_for_run(final.id)
    assert len(tasks) == 3
    statuses = [t.status for t in tasks]
    assert all(s == "succeeded" for s in statuses)

    loader_tasks = [t for t in tasks if t.kind == "loader_step"]
    indicator_tasks = [t for t in tasks if t.kind == "indicator_compute"]
    assert len(loader_tasks) == 2
    assert len(indicator_tasks) == 1

    assert all(t.ingestion_run_id is not None for t in loader_tasks)
    assert indicator_tasks[0].indicator_result_set_id is not None

    # DAG edges: each loader (after the first) depends on the
    # previous; the indicator depends on every loader.
    assert loader_tasks[0].depends_on_task_ids == []
    assert loader_tasks[1].depends_on_task_ids == [loader_tasks[0].id]
    assert set(indicator_tasks[0].depends_on_task_ids) == {t.id for t in loader_tasks}

    # Verify per-project results actually landed. RasterGridLoader
    # emits one observation per raster pixel intersecting the
    # region; the synthetic 20×20 raster covers the (0,0)→(1,1)
    # region with all 400 pixels in-region, so
    # ``population_per_sqkm`` produces one result per cell.
    rs_id = indicator_tasks[0].indicator_result_set_id
    assert rs_id is not None
    rows = project_backend.indicator_result.list_results(rs_id)
    assert len(rows) >= 100, f"expected ~400 result rows; got {len(rows)}"


@pytest.mark.integration
def test_orchestrator_loader_failure_marks_run_failed_and_skips_descendants(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """If a loader raises, the run aggregates to ``failed`` and all
    downstream tasks transition to ``skipped`` with an ``error``
    referencing the failing task."""
    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = _seed_project_backend(project_backend)
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())

    # Raster source path doesn't exist → RasterGridLoader fails.
    bogus_raster = tmp_path / "missing.tif"

    orch = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=[RegionLoader, RasterGridLoader],
        indicator_slugs=["population_per_sqkm"],
        sources={
            "region": seeded["region_src"],
            "raster_grid": seeded["raster_grid_src"],
        },
        params_by_role={
            "region": {
                "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                "feature_type_id": str(seeded["region_ftype"]),
            },
            "raster_grid": {
                "feature_type_id": str(seeded["grid_ftype"]),
                "source_path": str(bogus_raster),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
            },
        },
    )

    final = orch.run()

    assert final.status == "failed"
    tasks = global_backend.task.list_for_run(final.id)
    by_role = {
        t.node_ref.split(".")[1] if "." in t.node_ref else t.node_ref: t for t in tasks
    }
    assert by_role["region"].status == "succeeded"
    assert by_role["raster_grid"].status == "failed"
    assert by_role["population_per_sqkm"].status == "skipped"
    assert "upstream task" in (by_role["population_per_sqkm"].error or "")


@pytest.mark.integration
def test_dag_builder_resolves_upstream_loaders_via_registry(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Regression: build_apply_dag must pass the loader registry to
    topological_order, so callers can name only the leaf loader and
    have its upstream chain expanded."""
    from ghsci.orchestration import build_apply_dag
    from ghsci.storage.ids import RunId

    plan = build_apply_dag(
        run_id=RunId(uuid4()),
        loader_classes=[RasterGridLoader],  # leaf only
        indicator_slugs=["population_per_sqkm"],
    )
    role_order = [cls.__loader_spec__.integration_role for cls in plan.loader_classes]
    assert role_order == ["region", "raster_grid"]


@pytest.mark.integration
def test_bulk_insert_tasks_validates_run_id_exists(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Regression: tasks.run_id FK was dropped in migration 0002
    (DuckDB v1.x UPDATE-on-FK-parent limitation); the app-layer
    must validate that run_id exists before insert."""
    from ghsci.storage.errors import NotFoundError
    from ghsci.storage.ids import RunId, TaskId
    from ghsci.storage.interfaces.task import TaskWrite

    global_backend, _, _ = backends
    bogus_run_id = RunId(uuid4())

    with pytest.raises(NotFoundError, match="does not exist|not found"):
        global_backend.task.bulk_insert_tasks(
            [
                TaskWrite(
                    id=TaskId(uuid4()),
                    run_id=bogus_run_id,
                    kind="loader_step",
                    node_ref="x.y.z",
                )
            ]
        )


@pytest.mark.integration
def test_mark_task_running_rejects_non_ready_state_transition(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Regression: state machine guard. Architecture lifecycle is
    pending → ready → running → terminal; flipping a terminal task
    back to running is a logic bug that should raise."""
    from ghsci.storage.errors import PreconditionFailedError
    from ghsci.storage.ids import TaskId
    from ghsci.storage.interfaces.task import TaskWrite

    global_backend, _, project_id = backends
    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    run = global_backend.run.open_run(
        project_id=project_id,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="test",
        code_version="test",
    )
    tid = TaskId(uuid4())
    global_backend.task.bulk_insert_tasks(
        [
            TaskWrite(
                id=tid,
                run_id=run.id,
                kind="loader_step",
                node_ref="x.y.z",
                status="ready",
            )
        ]
    )
    from datetime import UTC
    from datetime import datetime as dt

    global_backend.task.mark_task_running(tid, started_at=dt.now(UTC))
    global_backend.task.complete_task(tid, status="succeeded", completed_at=dt.now(UTC))
    with pytest.raises(PreconditionFailedError, match="cannot transition"):
        global_backend.task.mark_task_running(tid, started_at=dt.now(UTC))


@pytest.mark.integration
def test_list_for_run_preserves_insertion_order(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Regression: tasks inserted in one batch must list in
    insertion order. Earlier code shared a single created_at across
    the batch, leaving order undefined."""
    from ghsci.storage.ids import TaskId
    from ghsci.storage.interfaces.task import TaskWrite

    global_backend, _, project_id = backends
    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    run = global_backend.run.open_run(
        project_id=project_id,
        config_snapshot_id=snap.id,
        kind="apply",
        intent_json={},
        scenario_id=None,
        created_by="test",
        code_version="test",
    )
    writes = [
        TaskWrite(
            id=TaskId(uuid4()),
            run_id=run.id,
            kind="loader_step",
            node_ref=f"node.{i}",
        )
        for i in range(10)
    ]
    global_backend.task.bulk_insert_tasks(writes)
    listed = global_backend.task.list_for_run(run.id)
    assert [t.node_ref for t in listed] == [f"node.{i}" for i in range(10)]


@pytest.mark.integration
def test_orchestrator_plumbs_artifact_dir_to_loader_runner(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Codex slice-4 review round 3 #1 (HIGH): the durable artifact_dir
    must reach LoaderContext via the production path
    (API -> Orchestrator -> LoaderRunner -> _build_context). A loader
    that emits durable side-artifacts (NetworkLoader; future analogues)
    will silently fail at apply time if any link in this chain drops
    the field.

    This test wires a fixture loader that asserts ``ctx.artifact_dir
    is not None`` from inside ``derive()``. If the orchestrator,
    runner, or context-builder ever drops the field, the loader's
    apply will raise and the run will end ``failed`` — surfaced
    here as the run status assertion."""
    global_backend, project_backend, project_id = backends

    from ghsci.loaders import loader_registry, source_loader
    from ghsci.loaders.builtins.region import RegionLoader
    from ghsci.loaders.types import CuratedWriteBatch, LoaderContext

    captured_artifact_dir: list[Path | None] = []

    # Snapshot the registry so the fixture loader's registration
    # under a unique role doesn't pollute later tests.
    saved_loaders = dict(loader_registry._loaders)  # noqa: SLF001
    role_name = f"artifact_sentinel_test_{uuid4().hex[:8]}"

    @source_loader(
        provider="derived",
        integration_role=role_name,
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _ArtifactSentinelLoader:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            captured_artifact_dir.append(ctx.artifact_dir)
            assert ctx.artifact_dir is not None, (
                "Orchestrator must thread artifact_dir into LoaderContext."
            )
            return CuratedWriteBatch()

    try:
        seeded = _seed_project_backend(project_backend)
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        global_backend.project_config.save_intent(project_id, _project_config())
        snap = global_backend.project_config.create_snapshot(
            project_id, _project_config(), source="api", code_version="test"
        )

        custom_src = project_backend.source_catalog.register_or_get_source(
            slot_name=role_name,
            provider="custom",
            storage_type="vector",
            integration_role="custom",
            loader="custom",
            upstream_version="v1",
            preset_id=None,
            citation={
                "title": "x",
                "attribution": "x",
                "license": "CC0-1.0",
                "citations": ["x"],
            },
        )

        artifact_root = tmp_path / "durable-artifacts" / str(project_id)
        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            artifact_dir=artifact_root,
            code_version="test",
            loader_classes=[RegionLoader, _ArtifactSentinelLoader],
            indicator_slugs=[],
            sources={"region": seeded["region_src"], role_name: custom_src.id},
            params_by_role={
                "region": {
                    "bounds": {"bbox": (0.0, 0.0, 1.0, 1.0)},
                    "feature_type_id": str(seeded["region_ftype"]),
                },
            },
        )

        final = orch.run()
        assert final.status == "succeeded", (
            f"orchestrated apply with artifact_dir failed: {final.status_reason!r}"
        )
    finally:
        loader_registry._loaders.clear()  # noqa: SLF001
        loader_registry._loaders.update(saved_loaders)  # noqa: SLF001
    # The fixture loader saw artifact_dir threaded all the way through.
    assert len(captured_artifact_dir) == 1
    captured = captured_artifact_dir[0]
    assert captured is not None
    # And the captured path is under the durable root we passed —
    # it's `artifact_root / <integration_role>` because the runner
    # splits per-role to mirror the scratch-dir layout.
    assert captured.is_relative_to(artifact_root), (
        f"captured artifact_dir {captured!s} is not under durable root "
        f"{artifact_root!s} — orchestrator dropped or rewrote the path."
    )
