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

from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.orchestration import Orchestrator
from ghsci.settings import ProjectConfig, RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_population_source, make_project_config
from tests._support.control_plane import register_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.real_chain import (
    POPULATION_DENSITY_SLUGS,
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id


def _project_config() -> ProjectConfig:
    # OSM is mandatory and the factory attaches it. These tests drive the
    # orchestrator with an EXPLICIT loader_classes=[Region, RasterGrid], so the
    # OSM source is only along for the ride (serialized into the snapshot) — no
    # OSM loader runs here.
    return make_project_config(
        name="orchestrator test",
        codename="orch-test",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )


# The 20×20 raster covering (0,0)→(1,1) ⇒ 400 grid cells, all in-region.
_RASTER_KWARGS = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}
_BBOX = (0.0, 0.0, 1.0, 1.0)
# A 2 x 2 square region.
_SQUARE_WKB_HEX = "010300000001000000050000000000000000000000000000000000000000000000000000000000000000000040000000000000004000000000000000400000000000000040000000000000000000000000000000000000000000000000"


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

    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)

    orch = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / "scratch",
        bbox=_BBOX,
    )

    final = orch.run()

    # Run terminal status
    assert final.status == "succeeded"
    assert final.completed_at is not None
    assert final.started_at is not None
    assert final.kind == "data_preparation"

    # Tasks: 2 loaders (region + raster_grid) + 3 indicators (``population_per_sqkm``
    # and the two stored results it divides), all succeeded with proper cross-DB ids
    # recorded. Reduced from the legacy 3-loader chain (Region + Grid + GhsPop) — the
    # raster IS the grid, so no separate synthetic grid loader was needed.
    tasks = global_backend.task.list_for_run(final.id)
    assert len(tasks) == 5
    statuses = [t.status for t in tasks]
    assert all(s == "succeeded" for s in statuses)

    loader_tasks = [t for t in tasks if t.kind == "loader_step"]
    indicator_tasks = {t.node_ref: t for t in tasks if t.kind == "indicator_compute"}
    assert len(loader_tasks) == 2
    assert set(indicator_tasks) == set(POPULATION_DENSITY_SLUGS)

    assert all(t.ingestion_run_id is not None for t in loader_tasks)
    assert all(t.indicator_result_set_id is not None for t in indicator_tasks.values())

    # DAG edges: each loader (after the first) depends on the
    # previous; every indicator depends on every loader, and the density on the
    # two results it divides.
    assert loader_tasks[0].depends_on_task_ids == []
    assert loader_tasks[1].depends_on_task_ids == [loader_tasks[0].id]
    loader_ids = {t.id for t in loader_tasks}
    density = indicator_tasks["population_per_sqkm"]
    assert set(density.depends_on_task_ids) == loader_ids | {
        indicator_tasks[slug].id for slug in ("grid_population", "grid_area_sqkm")
    }
    for slug in ("grid_population", "grid_area_sqkm"):
        assert set(indicator_tasks[slug].depends_on_task_ids) == loader_ids

    # Verify per-project results actually landed. RasterGridLoader
    # emits one observation per raster pixel intersecting the
    # region; the synthetic 20×20 raster covers the (0,0)→(1,1)
    # region with all 400 pixels in-region, so
    # ``population_per_sqkm`` produces one result per cell.
    rs_id = density.indicator_result_set_id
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
    seeded = seed_real_chain_backend(project_backend)

    # Raster source path doesn't exist → RasterGridLoader fails.
    bogus_raster = tmp_path / "missing.tif"

    orch = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=bogus_raster,
        scratch_dir=tmp_path / "scratch",
        bbox=_BBOX,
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

    # The run explains itself: ``run.error`` summarizes the task that actually
    # failed (its node_ref) — not NULL and not the cascade "skipped" reason — so
    # the Explore "Build failed" screen shows WHY. (Regression: previously the
    # terminal completion passed no error, leaving run.error NULL.)
    assert final.error, "failed run should carry a failure summary"
    assert by_role["raster_grid"].node_ref in final.error
    assert "upstream task" not in final.error


@pytest.mark.integration
@pytest.mark.parametrize(
    "dispatch_crashes", [False, True], ids=["succeeded", "dispatch_crashed"]
)
def test_staged_copies_are_gone_before_the_run_turns_terminal(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dispatch_crashes: bool,
) -> None:
    """A client polling the run reads a terminal status as "done" and may list
    the staging directory straight away (the uploads sandbox e2e test does), so
    the staged source copies must already be unlinked when the terminal status
    is written, not just after it. The dispatch-crash exit included."""
    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    # The staged copy IS the loader's input, as an uploaded source's is.
    (tmp_path / "staging").mkdir()
    staged = write_population_raster(
        tmp_path / "staging" / "staged_pop.tif", **_RASTER_KWARGS
    )

    orch = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=staged,
        scratch_dir=tmp_path / "scratch",
        bbox=_BBOX,
        with_indicator=False,
        cleanup_paths_on_terminal=[staged],
    )
    if dispatch_crashes:

        def _crash(*_: Any) -> Any:
            raise RuntimeError("repository write failed mid-dispatch")

        monkeypatch.setattr(orch, "_dispatch", _crash)

    staged_when_terminal: list[tuple[str, bool]] = []
    complete_run = global_backend.run.complete_run

    def _complete_run(run_id: Any, *, status: Any, **kwargs: Any) -> Any:
        staged_when_terminal.append((status, staged.exists()))
        return complete_run(run_id, status=status, **kwargs)

    monkeypatch.setattr(global_backend.run, "complete_run", _complete_run)

    final = orch.run()

    expected = "failed" if dispatch_crashes else "succeeded"
    assert final.status == expected
    assert staged_when_terminal == [(expected, False)], (
        "the run turned terminal with its staged copy still on disk: "
        f"{staged_when_terminal}"
    )


@pytest.mark.integration
def test_orchestrator_independent_loader_failure_does_not_skip_ready_sibling(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Fix (b): a failed loader only skips its transitive dependents —
    an INDEPENDENT ready loader still runs and produces its features,
    instead of being skipped by an unrelated failure.

    This models the GTFS-less symptom in miniature: a sibling loader
    that depends only on ``region`` (as a GTFS feed would) fails, but
    ``RasterGridLoader`` — also depending only on ``region`` — must
    still run and produce ``grid_cell`` features. Before the fix, ANY
    loader failure fail-fast-skipped every remaining task regardless of
    dependency, so RasterGrid was skipped and only ``region`` landed."""
    global_backend, project_backend, project_id = backends

    from ghsci.loaders import loader_registry, source_loader
    from ghsci.loaders.builtins.region import RegionLoader
    from ghsci.loaders.types import CuratedWriteBatch, LoaderContext

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)

    # An independent sibling loader that depends only on ``region`` and
    # always fails. Its role sorts before "raster_grid", so the
    # topological order runs it first — the fix must let raster_grid run
    # afterward anyway (it doesn't depend on the failing role).
    saved_loaders = dict(loader_registry._loaders)  # noqa: SLF001
    role_name = "failing_independent"

    @source_loader(
        provider="derived",
        integration_role=role_name,
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _FailingSibling:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            raise RuntimeError("simulated independent-loader failure")

    try:
        failing_src = project_backend.source_catalog.register_or_get_source(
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
        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
            loader_classes=[RegionLoader, _FailingSibling, RasterGridLoader],
            indicator_slugs=["population_per_sqkm"],
            sources={
                "region": seeded["region_src"],
                role_name: failing_src.id,
                "raster_grid": seeded["raster_grid_src"],
            },
            params_by_role={
                "region": {
                    "bounds": {"bbox": _BBOX},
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
    finally:
        loader_registry._loaders.clear()  # noqa: SLF001
        loader_registry._loaders.update(saved_loaders)  # noqa: SLF001

    tasks = global_backend.task.list_for_run(final.id)
    by_role = {
        t.node_ref.split(".")[1] if "." in t.node_ref else t.node_ref: t for t in tasks
    }
    assert by_role["region"].status == "succeeded"
    assert by_role[role_name].status == "failed"
    # The crux: RasterGrid was NOT skipped — it ran despite the unrelated
    # sibling failure...
    assert by_role["raster_grid"].status == "succeeded"
    # ...and actually produced grid_cell features.
    grid_feats = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert len(grid_feats) > 0, "RasterGrid was skipped — independent loader not run"
    # The indicator still skips (every indicator depends on the full
    # loader chain — the conservative v1 task edge) and the run is failed.
    assert by_role["population_per_sqkm"].status == "skipped"
    assert final.status == "failed"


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
def test_dag_task_identity_is_stable_for_restart_replanning(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """The same phase adopts its durable tasks after a process restart."""
    from ghsci.orchestration import build_apply_dag
    from ghsci.storage.ids import RunId

    run_id = RunId(uuid4())
    first = build_apply_dag(
        run_id=run_id,
        loader_classes=[RasterGridLoader],
        indicator_slugs=["population_per_sqkm"],
    )
    replay = build_apply_dag(
        run_id=run_id,
        loader_classes=[RasterGridLoader],
        indicator_slugs=["population_per_sqkm"],
    )
    another_run = build_apply_dag(
        run_id=RunId(uuid4()),
        loader_classes=[RasterGridLoader],
        indicator_slugs=["population_per_sqkm"],
    )

    assert [task.id for task in replay.tasks] == [task.id for task in first.tasks]
    assert [task.id for task in another_run.tasks] != [task.id for task in first.tasks]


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
        kind="data_preparation",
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
        kind="data_preparation",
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
        seeded = seed_real_chain_backend(project_backend)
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


# ---- indicator_computation runs (the ingest/indicator pipeline split) -----------


@pytest.mark.integration
def test_indicator_computation_run_computes_against_prior_ingest(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """An ``Orchestrator`` with ``loader_classes=[]`` +
    ``indicator_slugs=[...]`` runs the indicator phase against the data a
    prior ingest-only apply wrote: run kind ``indicator_computation``, one
    ``indicator_compute`` task per indicator with NO loader dependencies (the
    density depends only on the two results it divides), result rows landed."""
    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)

    # Phase 1: ingest-only apply (no indicator tasks).
    ingest = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / "scratch-ingest",
        bbox=_BBOX,
        with_indicator=False,
    ).run()
    assert ingest.status == "succeeded"
    assert ingest.kind == "data_preparation"
    ingest_tasks = global_backend.task.list_for_run(ingest.id)
    assert all(t.kind == "loader_step" for t in ingest_tasks)

    # Phase 2: recompute indicators from the prepared project data.
    orch = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch-indicators",
        code_version="test",
        loader_classes=[],
        indicator_slugs=list(POPULATION_DENSITY_SLUGS),
        sources={},
        params_by_role={},
    )
    final = orch.run()

    assert final.status == "succeeded"
    assert final.kind == "indicator_computation"
    tasks = {t.node_ref: t for t in global_backend.task.list_for_run(final.id)}
    assert set(tasks) == set(POPULATION_DENSITY_SLUGS)
    assert all(t.kind == "indicator_compute" for t in tasks.values())
    assert all(t.status == "succeeded" for t in tasks.values())
    producers = {tasks[slug].id for slug in ("grid_population", "grid_area_sqkm")}
    assert all(
        tasks[t].depends_on_task_ids == [] for t in tasks if t != "population_per_sqkm"
    )
    task = tasks["population_per_sqkm"]
    assert set(task.depends_on_task_ids) == producers
    assert task.indicator_result_set_id is not None
    rows = project_backend.indicator_result.list_results(task.indicator_result_set_id)
    assert len(rows) >= 100, f"expected ~400 result rows; got {len(rows)}"


@pytest.mark.integration
def test_publish_auto_prunes_superseded_result_history(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Publishing a new generation prunes the history it superseded, in the
    same dispatch — a project's result table stays at steady-state minimum
    without an operator reclaim."""
    from datetime import UTC, datetime
    from uuid import uuid4 as _uuid4

    from ghsci.storage.errors import NotFoundError
    from ghsci.storage.ids import IndicatorResultGenerationId, TaskId

    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
    ingest = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / "scratch-ingest",
        bbox=_BBOX,
        with_indicator=False,
    ).run()
    assert ingest.status == "succeeded"

    # A previously published result set for the same indicator/dimensions —
    # exactly what a re-run leaves behind.
    prior = project_backend.indicator_result.open_result_set(
        indicator_slug="population_per_sqkm",
        task_run_id=TaskId(_uuid4()),
        scenario_id=None,
        config_snapshot_id=snap.id,
        parameters_hash="prior",
        parameters_json={},
        input_fingerprint="prior",
        code_version="test",
    )
    project_backend.indicator_result.complete_result_set(
        prior.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    project_backend.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(_uuid4()),
        scenario_id=None,
        network_mode=None,
        config_snapshot_id=snap.id,
        result_set_ids=[prior.id],
        published_at=datetime.now(UTC),
    )

    final = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch-indicators",
        code_version="test",
        loader_classes=[],
        indicator_slugs=list(POPULATION_DENSITY_SLUGS),
        sources={},
        params_by_role={},
    ).run()
    assert final.status == "succeeded"

    current = project_backend.indicator_result.find_current_succeeded_result_set(
        indicator_slug="population_per_sqkm", scenario_id=None
    )
    assert current.id != prior.id
    assert project_backend.indicator_result.list_results(current.id)
    # The superseded set is already gone — pruned by the publish, not by a
    # later reclaim call.
    with pytest.raises(NotFoundError):
        project_backend.indicator_result.list_results(prior.id)
    from ghsci.indicators._ephemeral import ephemeral_slugs_to_grain

    residual = project_backend.indicator_result.prune_result_history(
        ephemeral_slugs_to_grain=ephemeral_slugs_to_grain(), dry_run=True
    )
    assert residual.superseded_sets_deleted == 0


@pytest.mark.integration
def test_a_loader_only_run_leaves_the_published_results_current(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Data preparation runs no indicators, so it has no manifest to publish.

    It used to publish an EMPTY generation under its own run id, which moved the
    serving pointer off the current results: every reader saw no indicators
    until the indicator phase published, and for good if that phase failed.
    """
    from datetime import UTC, datetime
    from uuid import uuid4 as _uuid4

    from ghsci.indicators import indicator_registry
    from ghsci.storage.ids import IndicatorResultGenerationId, TaskId

    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
    published = project_backend.indicator_result.open_result_set(
        indicator_slug="population_per_sqkm",
        task_run_id=TaskId(_uuid4()),
        scenario_id=None,
        config_snapshot_id=snap.id,
        parameters_hash="published",
        parameters_json={},
        input_fingerprint="published",
        code_version="test",
    )
    project_backend.indicator_result.complete_result_set(
        published.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    project_backend.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(_uuid4()),
        scenario_id=None,
        network_mode=None,
        config_snapshot_id=snap.id,
        result_set_ids=[published.id],
        published_at=datetime.now(UTC),
    )

    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
    ingest = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / "scratch-ingest",
        bbox=_BBOX,
        with_indicator=False,
    ).run()
    assert ingest.status == "succeeded"

    current = project_backend.indicator_result.find_current_succeeded_result_set(
        indicator_slug="population_per_sqkm", scenario_id=None
    )
    assert current is not None
    assert current.id == published.id


@pytest.mark.integration
def test_successful_loader_run_prunes_stale_tier2_artifacts(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """A successful run of the loader chain reaps Tier-2 artifacts the run did
    not touch — catalog rows and their directories — under this project's
    artifact root only."""
    from ghsci.cache import ArtifactCache
    from ghsci.storage.sqlite.backend import SqliteControlPlane

    global_backend, project_backend, project_id = backends
    catalog_path = tmp_path / "catalog.sqlite"
    artifact_root = tmp_path / "artifacts" / str(project_id)
    foreign_root = tmp_path / "artifacts" / "other-project"

    def _payload(staging: Path) -> None:
        (staging / "data.bin").write_bytes(b"stale")

    cache = ArtifactCache(catalog_path)
    try:
        for key, root in (("a" * 64, artifact_root), ("b" * 64, foreign_root)):
            cache.get_or_build(
                root / "osm" / "standardized" / key[:16],
                ["data.bin"],
                _payload,
                artifact_key=key,
                artifact_kind="osm_standardized_geoparquet",
                producer="test",
                producer_version="1",
            )
    finally:
        cache.close()

    # the runner pins every source it reads; a pin belongs to a registered project
    register_project(catalog_path, project_id)
    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
    final = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        seeded=seeded,
        raster_path=raster,
        scratch_dir=tmp_path / "scratch",
        bbox=_BBOX,
        with_indicator=False,
        artifact_dir=artifact_root,
        cache_catalog_path=catalog_path,
        cache_enabled=True,
    ).run()
    assert final.status == "succeeded"

    # This project's untouched artifact: catalog row and key directory gone.
    assert not (artifact_root / "osm" / "standardized" / ("a" * 16)).exists()
    # Another project's artifact under a different root: untouched.
    assert (foreign_root / "osm" / "standardized" / ("b" * 16)).exists()
    plane = SqliteControlPlane(catalog_path)
    try:
        assert plane.cache_catalog.get_artifact("a" * 64) is None
        assert plane.cache_catalog.get_artifact("b" * 64) is not None
    finally:
        plane.close()


@pytest.mark.integration
def test_indicator_computation_run_with_all_indicators_failed_is_failed(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """``partial_success`` means "the loader chain completed but some
    indicators failed" — an indicator computation phase where EVERY indicator failed
    produced nothing and must aggregate to ``failed``."""
    from collections.abc import Iterator as _Iterator

    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        FeatureInput,
        IndicatorContext,
        IndicatorResultRow,
    )

    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    project_backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )

    @indicator(
        slug="orchtest_always_fails",
        name="kernel that always raises",
        computation_kind="direct",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={"region": FeatureInput(feature_type_slug="region")},
    )
    def _failing_kernel(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> _Iterator[IndicatorResultRow]:
        raise RuntimeError("forced indicator failure")

    try:
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
            loader_classes=[],
            indicator_slugs=["orchtest_always_fails"],
            sources={},
            params_by_role={},
        )
        final = orch.run()
    finally:
        indicator_registry.unregister("orchtest_always_fails")

    assert final.status == "failed", (
        "an indicator computation phase with zero successful indicators must be "
        f"'failed', not {final.status!r}"
    )
    tasks = global_backend.task.list_for_run(final.id)
    assert [t.status for t in tasks] == ["failed"]


@pytest.mark.integration
def test_parallel_dispatch_runs_independent_producers_concurrently_then_composite(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """T3: with ``indicator_max_workers=2`` two independent producers execute
    CONCURRENTLY (each kernel blocks until the other has started — sequential
    dispatch would deadlock into the timeout), and the composite that requires
    both still runs strictly after them (ready-set ordering), consuming both
    result sets."""
    import threading
    from collections.abc import Iterator as _Iterator
    from datetime import UTC, datetime
    from uuid import uuid4 as _uuid4

    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        FeatureInput,
        IndicatorContext,
        IndicatorResultInput,
        IndicatorResultRow,
    )
    from ghsci.principal import acting_as, current_principal
    from ghsci.storage.ids import IngestionRunId
    from ghsci.storage.interfaces.feature import FeatureWrite

    global_backend, project_backend, project_id = backends
    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )

    region_type = project_backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    src = project_backend.source_catalog.register_or_get_source(
        slot_name="seed",
        provider="x",
        storage_type="vector",
        integration_role="region",
        loader="x",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    [region] = project_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=region_type.id,
                type_slug="region",
                source_id=src.id,
                ingestion_run_id=IngestionRunId(_uuid4()),
                geometry_wkb_hex=_SQUARE_WKB_HEX,
                source_record_ref="region-1",
                valid_from=datetime.now(UTC),
            )
        ]
    )

    started_a = threading.Event()
    started_b = threading.Event()
    principal = str(_uuid4())

    def _producer_kernel(
        my_event: threading.Event, other_event: threading.Event, value: float
    ) -> Any:
        def _k(
            ctx: IndicatorContext, inputs: dict, params: Any
        ) -> _Iterator[IndicatorResultRow]:
            assert current_principal() == principal
            my_event.set()
            # Concurrency proof: block until the sibling producer has ALSO
            # started. Sequential dispatch never starts the sibling → timeout.
            assert other_event.wait(timeout=20), (
                "sibling producer never started — dispatch is not parallel"
            )
            yield IndicatorResultRow(feature_id=region.id, value=value)

        return _k

    indicator(
        slug="orchpar_producer_a",
        name="parallel producer A",
        computation_kind="direct",
        result_grain="region",
        value_type="numeric",
        aggregation_method="mean",
        inputs={"region": FeatureInput(feature_type_slug="region")},
    )(_producer_kernel(started_a, started_b, 1.0))
    indicator(
        slug="orchpar_producer_b",
        name="parallel producer B",
        computation_kind="direct",
        result_grain="region",
        value_type="numeric",
        aggregation_method="mean",
        inputs={"region": FeatureInput(feature_type_slug="region")},
    )(_producer_kernel(started_b, started_a, 2.0))

    @indicator(
        slug="orchpar_composite",
        name="composite over both producers",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        aggregation_method="mean",
        inputs={
            "a": IndicatorResultInput(dependency_indicator_slug="orchpar_producer_a"),
            "b": IndicatorResultInput(dependency_indicator_slug="orchpar_producer_b"),
        },
    )
    def _composite(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> _Iterator[IndicatorResultRow]:
        assert current_principal() == principal
        total = sum(r.value_numeric for r in inputs["a"]) + sum(
            r.value_numeric for r in inputs["b"]
        )
        yield IndicatorResultRow(feature_id=region.id, value=total)

    try:
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
            loader_classes=[],
            indicator_slugs=[
                "orchpar_producer_a",
                "orchpar_producer_b",
                "orchpar_composite",
            ],
            sources={},
            params_by_role={},
            indicator_max_workers=2,
        )
        with acting_as(principal):
            final = orch.run()
    finally:
        for slug in (
            "orchpar_producer_a",
            "orchpar_producer_b",
            "orchpar_composite",
        ):
            indicator_registry.unregister(slug)

    assert final.status == "succeeded"
    tasks = {t.node_ref: t for t in global_backend.task.list_for_run(final.id)}
    assert all(t.status == "succeeded" for t in tasks.values())
    comp_rs = tasks["orchpar_composite"].indicator_result_set_id
    [row] = project_backend.indicator_result.list_results(comp_rs)
    assert row.value_numeric == 3.0


@pytest.mark.integration
@pytest.mark.parametrize("workers", [1, 4])
def test_failed_producer_skips_dependent_composite(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path, workers: int
) -> None:
    """A composite whose required ``IndicatorResultInput`` producer failed in
    THIS run is skipped — it must not fall back to the producer's result_set
    from a PREVIOUS run and land a "succeeded" composite mixing data epochs.
    Also verifies the producer→composite task edge is persisted on the DAG.
    Parametrized over sequential and parallel dispatch (the cascade must hold
    under the thread-pool scheduler too)."""
    from collections.abc import Iterator as _Iterator
    from datetime import UTC, datetime
    from uuid import uuid4 as _uuid4

    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        FeatureInput,
        IndicatorContext,
        IndicatorResultInput,
        IndicatorResultRow,
    )
    from ghsci.storage.ids import IndicatorResultGenerationId, TaskId

    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    project_backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )

    composite_ran = False

    @indicator(
        slug="orchtest_producer",
        name="producer that raises",
        computation_kind="direct",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={"region": FeatureInput(feature_type_slug="region")},
    )
    def _producer(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> _Iterator[IndicatorResultRow]:
        raise RuntimeError("forced producer failure")

    @indicator(
        slug="orchtest_dependent",
        name="composite on the failing producer",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "up": IndicatorResultInput(dependency_indicator_slug="orchtest_producer")
        },
    )
    def _dependent(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> _Iterator[IndicatorResultRow]:
        nonlocal composite_ran
        composite_ran = True
        return iter(())

    try:
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        # Mixed-epoch bait: a prior succeeded producer result_set. Without the
        # skip cascade, the composite's input resolution would find it and the
        # composite would "succeed" against the stale epoch.
        prior = project_backend.indicator_result.open_result_set(
            indicator_slug="orchtest_producer",
            task_run_id=TaskId(_uuid4()),
            scenario_id=None,
            config_snapshot_id=snap.id,
            parameters_hash="prior",
            parameters_json={},
            input_fingerprint="prior",
            code_version="test",
        )
        project_backend.indicator_result.complete_result_set(
            prior.id, status="succeeded", completed_at=datetime.now(UTC)
        )
        project_backend.indicator_result.publish_generation(
            generation_id=IndicatorResultGenerationId(_uuid4()),
            scenario_id=None,
            network_mode=None,
            config_snapshot_id=snap.id,
            result_set_ids=[prior.id],
            published_at=datetime.now(UTC),
        )

        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
            loader_classes=[],
            indicator_slugs=["orchtest_producer", "orchtest_dependent"],
            sources={},
            params_by_role={},
            indicator_max_workers=workers,
        )
        final = orch.run()
    finally:
        indicator_registry.unregister("orchtest_producer")
        indicator_registry.unregister("orchtest_dependent")

    assert final.status == "failed"
    tasks = {t.node_ref: t for t in global_backend.task.list_for_run(final.id)}
    assert tasks["orchtest_producer"].status == "failed"
    dependent = tasks["orchtest_dependent"]
    assert dependent.status == "skipped"
    assert "upstream indicator failed" in (dependent.error or "")
    assert dependent.indicator_result_set_id is None
    # Producer→composite edge persisted on the task DAG.
    assert tasks["orchtest_producer"].id in dependent.depends_on_task_ids
    # The composite kernel never executed and no result_set was opened for it.
    assert not composite_ran
    # A failed replacement never advances the serving pointer.
    assert (
        project_backend.indicator_result.find_current_succeeded_result_set(
            indicator_slug="orchtest_producer", scenario_id=None
        ).id
        == prior.id
    )
    assert (
        project_backend.indicator_result.find_current_succeeded_result_set(
            indicator_slug="orchtest_dependent", scenario_id=None
        )
        is None
    )


@pytest.mark.integration
def test_failed_optional_producer_skips_dependent_consumer(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """The skip cascade covers OPTIONAL ``IndicatorResultInput`` deps too: a
    scheduled-and-failed optional producer (the ``sp_access_pt_any_score.gtfs``
    shape) skips its consumer instead of letting it consume the producer's
    PREVIOUS-run result_set — the optional-path epoch-mixing residual. The
    absent-fallback still applies only when the producer isn't scheduled."""
    from collections.abc import Iterator as _Iterator
    from datetime import UTC, datetime
    from uuid import uuid4 as _uuid4

    from ghsci.indicators import indicator_registry
    from ghsci.indicators.decorator import indicator
    from ghsci.indicators.idl import (
        FeatureInput,
        IndicatorContext,
        IndicatorResultInput,
        IndicatorResultRow,
    )
    from ghsci.storage.ids import TaskId

    global_backend, project_backend, project_id = backends

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    project_backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )

    consumer_ran = False

    @indicator(
        slug="orchtest_opt_producer",
        name="optional producer that raises",
        computation_kind="direct",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={"region": FeatureInput(feature_type_slug="region")},
    )
    def _opt_producer(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> _Iterator[IndicatorResultRow]:
        raise RuntimeError("forced optional-producer failure")

    @indicator(
        slug="orchtest_opt_consumer",
        name="consumer with an optional input on the failing producer",
        computation_kind="composite",
        result_grain="region",
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=1.0,
        aggregation_method="mean",
        inputs={
            "up": IndicatorResultInput(
                dependency_indicator_slug="orchtest_opt_producer",
                required=False,
            )
        },
    )
    def _opt_consumer(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> _Iterator[IndicatorResultRow]:
        nonlocal consumer_ran
        consumer_ran = True
        return iter(())

    try:
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        # Mixed-epoch bait: without the optional-dep cascade the consumer would
        # resolve this prior result_set and "succeed" against the stale epoch.
        prior = project_backend.indicator_result.open_result_set(
            indicator_slug="orchtest_opt_producer",
            task_run_id=TaskId(_uuid4()),
            scenario_id=None,
            config_snapshot_id=snap.id,
            parameters_hash="prior",
            parameters_json={},
            input_fingerprint="prior",
            code_version="test",
        )
        project_backend.indicator_result.complete_result_set(
            prior.id, status="succeeded", completed_at=datetime.now(UTC)
        )

        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
            loader_classes=[],
            indicator_slugs=["orchtest_opt_producer", "orchtest_opt_consumer"],
            sources={},
            params_by_role={},
        )
        final = orch.run()
    finally:
        indicator_registry.unregister("orchtest_opt_producer")
        indicator_registry.unregister("orchtest_opt_consumer")

    assert final.status == "failed"
    tasks = {t.node_ref: t for t in global_backend.task.list_for_run(final.id)}
    assert tasks["orchtest_opt_producer"].status == "failed"
    consumer = tasks["orchtest_opt_consumer"]
    assert consumer.status == "skipped"
    assert "upstream indicator failed" in (consumer.error or "")
    # The optional edge is persisted on the task DAG too.
    assert tasks["orchtest_opt_producer"].id in consumer.depends_on_task_ids
    assert not consumer_ran


@pytest.mark.integration
def test_orchestrator_fatal_db_invalidation_stops_the_loader_chain(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """The INVERSE of
    ``test_orchestrator_independent_loader_failure_does_not_skip_ready_sibling``
    — read the two together, and do not "fix" one by breaking the other.

    Dependency-aware continuation is right for an ordinary loader failure: an
    independent sibling can still run and commit its rows. It is catastrophic
    for a fatal, because the project database itself is dead — every remaining
    loader would fail identically on the same poisoned connection, burying the
    one root cause under N copies of its consequences.

    So here the independent sibling that WOULD have run must be ``skipped``,
    and the run's error must name the loader that actually died.

    The throwaway loader raises ``DatabaseInvalidatedError`` directly, so no
    database is harmed and the test stays Tier-4-cheap.
    """
    global_backend, project_backend, project_id = backends

    from ghsci.loaders import loader_registry, source_loader
    from ghsci.loaders.builtins.region import RegionLoader
    from ghsci.loaders.types import CuratedWriteBatch, LoaderContext
    from ghsci.storage.errors import DatabaseInvalidatedError

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    seeded = seed_real_chain_backend(project_backend)
    raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)

    saved_loaders = dict(loader_registry._loaders)  # noqa: SLF001
    role_name = "fatal_independent"
    evicted: list[str] = []

    @source_loader(
        provider="derived",
        integration_role=role_name,
        upstream_loaders=["region"],
        transformation_steps=["derive"],
        standardized_contract="vector_v1",
    )
    class _FatalSibling:
        def derive(
            self, ctx: LoaderContext, upstreams: dict[str, Any]
        ) -> CuratedWriteBatch:
            raise DatabaseInvalidatedError(
                "DuckDB database invalidated by a fatal error: FATAL Error: "
                "Unsupported geometry type in legacy geometry"
            )

    try:
        fatal_src = project_backend.source_catalog.register_or_get_source(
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
        orch = Orchestrator(
            global_backend=global_backend,
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
            loader_classes=[RegionLoader, _FatalSibling, RasterGridLoader],
            indicator_slugs=["population_per_sqkm"],
            on_project_database_invalidated=lambda: evicted.append("evicted"),
            sources={
                "region": seeded["region_src"],
                role_name: fatal_src.id,
                "raster_grid": seeded["raster_grid_src"],
            },
            params_by_role={
                "region": {
                    "bounds": {"bbox": _BBOX},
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
    finally:
        loader_registry._loaders.clear()  # noqa: SLF001
        loader_registry._loaders.update(saved_loaders)  # noqa: SLF001

    tasks = global_backend.task.list_for_run(final.id)
    by_role = {
        t.node_ref.split(".")[1] if "." in t.node_ref else t.node_ref: t for t in tasks
    }
    # Work committed BEFORE the fatal is still recorded — the fatal is not
    # retroactive.
    assert by_role["region"].status == "succeeded"
    assert by_role[role_name].status == "failed"
    # THE CRUX, and the exact inverse of the sibling test: the independent
    # loader must NOT run.
    assert by_role["raster_grid"].status == "skipped"
    grid_feats = project_backend.feature.list_current_features(
        feature_type_slug="grid_cell"
    )
    assert grid_feats == [], "a loader ran after the database was invalidated"
    assert by_role["population_per_sqkm"].status == "skipped"
    assert final.status == "failed"
    # The run's error names the ROOT cause, not the cascade.
    assert final.error is not None
    assert role_name in final.error
    # The poisoned cached handle is evicted, after finalization.
    assert evicted == ["evicted"]


@pytest.mark.integration
def test_complete_refuses_a_failed_task_without_a_failure_envelope(
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    """Guards against a NEW failure path being added that skips the envelope.

    The envelope has to be built at the ``except`` site while the exception is
    live — by the time a failure reaches ``_complete`` as ``str(exc)`` the type,
    stable code, cause chain and traceback are gone. Raised rather than
    asserted, because ``python -O`` strips assertions.
    """
    global_backend, project_backend, project_id = backends
    from ghsci.storage.errors import OrchestrationInvariantError

    global_backend.project_config.save_intent(project_id, _project_config())
    snap = global_backend.project_config.create_snapshot(
        project_id, _project_config(), source="api", code_version="test"
    )
    orch = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        scratch_dir=tmp_path / "scratch",
        code_version="test",
        loader_classes=[],
        indicator_slugs=[],
        sources={},
    )

    with pytest.raises(OrchestrationInvariantError):
        orch._complete(uuid4(), "failed", error="no envelope supplied")  # noqa: SLF001
