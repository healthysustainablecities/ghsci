"""End-to-end reuse-check contract on the real backend + real worker.

Pins the three behaviours that make the cheap path safe AND fast:
- an unchanged indicator short-circuits BEFORE input resolution (proven by
  the absence of the resolve_inputs phase on the second run);
- a data mutation (observation value change) forces a full recompute into a
  NEW result set — no false cache hit;
- the audit trail keeps the detailed row-level fingerprint on every real
  compute.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators.worker import IndicatorWorker
from ghsci.performance import TaskPerformanceRecorder, bind_task_performance
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_population_source, make_project_config
from tests._support.duckdb_backend import duckdb_backend
from tests._support.grid import layer_write
from tests._support.progress import plane_progress
from tests._support.real_chain import (
    POPULATION_DENSITY_SLUGS,
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)

_BBOX = (0.0, 0.0, 0.2, 0.2)
_RASTER_KWARGS = {"shape": (20, 20), "origin": (0.0, 1.0), "pixel": 0.05}


@pytest.fixture
def prepared(
    tmp_path: Path, plane: SqliteControlPlane
) -> Iterator[tuple[Any, Any, ProjectId, Any]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        config = make_project_config(
            name="reuse contract",
            codename="reuse-contract",
            region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
            population=make_population_source(
                preset="ghs_pop_2023a", params={"year": 2020}
            ),
        )
        plane.project_config.save_intent(project_id, config)
        snap = plane.project_config.create_snapshot(
            project_id, config, source="api", code_version="test"
        )
        seeded = seed_real_chain_backend(project_backend)
        raster = write_population_raster(tmp_path / "pop.tif", **_RASTER_KWARGS)
        ingest = build_real_orchestrator(
            global_backend=plane_progress(plane, project_id),
            project_backend=project_backend,
            project_id=project_id,
            config_snapshot_id=snap.id,
            seeded=seeded,
            raster_path=raster,
            scratch_dir=tmp_path / "scratch",
            bbox=_BBOX,
            with_indicator=False,
        ).run()
        assert ingest.status == "succeeded"
        yield global_backend, project_backend, project_id, snap


def _worker(project_backend: Any, project_id: Any, snap: Any, tmp: Path) -> Any:
    return IndicatorWorker(
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        registry=indicator_registry,
        scratch_dir=tmp,
        code_version="test",
        input_cache=RunScopedInputCache(),
    )


def _run(worker: Any) -> tuple[Any, dict[str, float]]:
    # ``population_per_sqkm`` divides two stored results: compute them first.
    for upstream in POPULATION_DENSITY_SLUGS[:-1]:
        assert worker.run_indicator(upstream).status == "succeeded"
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder):
        rs = worker.run_indicator("population_per_sqkm")
    return rs, recorder.snapshot().phases


@pytest.mark.integration
def test_unchanged_rerun_short_circuits_before_resolution(
    prepared: tuple[Any, Any, ProjectId, Any], tmp_path: Path
) -> None:
    _, project_backend, project_id, snap = prepared

    first_rs, first_phases = _run(
        _worker(project_backend, project_id, snap, tmp_path / "w1")
    )
    assert first_rs.status == "succeeded"
    assert "kernel" in first_phases, "first run must really compute"
    assert "reuse_check" in first_phases

    second_rs, second_phases = _run(
        _worker(project_backend, project_id, snap, tmp_path / "w2")
    )
    assert second_rs.id == first_rs.id, "unchanged inputs must reuse the set"
    assert "resolve_inputs" not in second_phases, (
        "the reuse hit must return BEFORE input resolution"
    )
    assert "kernel" not in second_phases

    # Audit: the computed set carries the detailed row-level fingerprint.
    lineage = first_rs.lineage_json or {}
    assert lineage.get("audit_row_fingerprint"), first_rs.lineage_json


@pytest.mark.integration
def test_observation_value_change_forces_a_full_recompute(
    prepared: tuple[Any, Any, ProjectId, Any], tmp_path: Path
) -> None:
    _, project_backend, project_id, snap = prepared

    first_rs, _ = _run(_worker(project_backend, project_id, snap, tmp_path / "w1"))

    # Mutate one population observation value through the write path the
    # loaders use (retire + reinsert with a fresh lineage).
    obs = project_backend.observation.list_current_observations(
        attribute_key="population_total", feature_type_slug="grid_cell"
    )
    assert obs
    target = obs[0]
    project_backend.observation.write_current_observations(
        [
            target.model_copy(
                update={"value_numeric": (target.value_numeric or 0.0) + 123.0}
            )
        ]
    )

    third_rs, third_phases = _run(
        _worker(project_backend, project_id, snap, tmp_path / "w3")
    )
    assert third_rs.id != first_rs.id, "a mutated input must NEVER cache-hit"
    assert "kernel" in third_phases, "the mutation must trigger a real compute"


_HEAT = "urban_heat_land_surface_temp_c"


def _store_heat(project_backend: Any, value: float, run: str) -> None:
    """The temperature of every square, as a run of the heat loader named ``run``."""
    squares = project_backend.feature.list_current_feature_ids(
        feature_type_slug="grid_cell"
    )
    write = layer_write(project_backend, "lst_c", dict.fromkeys(squares, value))
    project_backend.grid_layers.put(
        dataclasses.replace(write, lineage_json={"run": run})
    )


@pytest.mark.integration
def test_equal_values_from_a_new_run_keep_the_indicator(
    prepared: tuple[Any, Any, ProjectId, Any], tmp_path: Path
) -> None:
    _, project_backend, project_id, snap = prepared
    _store_heat(project_backend, 30.0, "first")
    first = _worker(project_backend, project_id, snap, tmp_path / "w1").run_indicator(
        _HEAT
    )
    assert project_backend.indicator_result.list_results(first.id)
    row = project_backend.grid_layers.input("lst_c")

    _store_heat(project_backend, 30.0, "second")
    assert project_backend.grid_layers.input("lst_c") != row  # a new run's row
    again = _worker(project_backend, project_id, snap, tmp_path / "w2").run_indicator(
        _HEAT
    )
    assert again.id == first.id


@pytest.mark.integration
def test_a_changed_value_moves_the_reuse_key(
    prepared: tuple[Any, Any, ProjectId, Any], tmp_path: Path
) -> None:
    _, project_backend, project_id, snap = prepared

    def run(value: float, tmp: str) -> Any:
        _store_heat(project_backend, value, "run")
        worker = _worker(project_backend, project_id, snap, tmp_path / tmp)
        return worker.run_indicator(_HEAT)

    first, second = run(30.0, "w1"), run(30.0 + 1e-12, "w2")
    assert second.id != first.id
    assert second.input_fingerprint != first.input_fingerprint
    stored = project_backend.indicator_result.list_results(second.id)
    assert {row.value_numeric for row in stored} == {30.0 + 1e-12}
