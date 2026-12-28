"""A run's lineage names its datasets, and a reused ingestion run its phase.

Two applies of the real ``[RegionLoader, RasterGridLoader]`` chain plus
``population_per_sqkm``: the second reuses every loader's ingestion run. The run's
OpenLineage events name the files the loaders read (with their SHA-256) as input
datasets and the result sets it published as output datasets, and the reused
ingestion runs point at the phase that reused them, not the one that first made
them.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci._hashing import sha256_file
from ghsci.indicators.methodology import policy_sha256, resolve_methodology
from ghsci.orchestration import InMemoryLineageEmitter
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.progress import phase_tasks, plane_progress
from tests._support.real_chain import (
    POPULATION_DENSITY_SLUGS,
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)

_BBOX = (0.0, 0.0, 0.2, 0.2)


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        yield (
            global_backend,
            global_backend.open_project_backend(project_id),
            project_id,
        )


def _apply(
    backends: tuple[Any, Any, ProjectId],
    plane: SqliteControlPlane,
    tmp_path: Path,
    scratch: str,
    emitter: InMemoryLineageEmitter,
) -> Any:
    global_backend, project_backend, project_id = backends
    config = make_project_config(
        name="lineage", codename="lineage", region=RegionFromBounds(bbox=(0, 0, 1, 1))
    )
    seed_project(plane.project_config, project_id, config)
    snapshot = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    raster = tmp_path / "pop.tif"
    if not raster.exists():
        write_population_raster(raster, shape=(20, 20), origin=(0.0, 1.0), pixel=0.05)
    return build_real_orchestrator(
        global_backend=plane_progress(plane, project_id),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snapshot.id,
        seeded=seed_real_chain_backend(project_backend),
        raster_path=raster,
        scratch_dir=tmp_path / scratch,
        bbox=_BBOX,
        lineage_emitter=emitter,
    ).run()


def _ingestion_runs(
    plane: SqliteControlPlane, project_backend: Any, run: Any
) -> list[Any]:
    ids = [
        task.ingestion_run_id
        for task in phase_tasks(plane, run.id)
        if task.ingestion_run_id is not None
    ]
    assert ids, "the chain's loaders record their ingestion runs"
    return [project_backend.ingestion_run.get(run_id) for run_id in ids]


@pytest.mark.integration
def test_a_run_names_its_datasets_and_a_reused_ingestion_run_its_phase(
    backends: tuple[Any, Any, ProjectId], plane: SqliteControlPlane, tmp_path: Path
) -> None:
    _, project_backend, project_id = backends
    emitter = InMemoryLineageEmitter()
    run = _apply(backends, plane, tmp_path, "scratch-1", emitter)
    assert run.status == "succeeded"

    start, complete = emitter.events
    assert [e.eventType.name for e in emitter.events] == ["START", "COMPLETE"]
    assert start.run.runId == complete.run.runId == str(run.id)
    assert start.run.facets["ghsci_apply"]["project_id"] == str(project_id)
    assert (start.job.namespace, start.job.name) == (
        "ghsci",
        f"data_preparation.{project_id}",
    )
    raster = str(tmp_path / "pop.tif")
    inputs = {d.name: d for d in complete.inputs}
    assert raster in inputs, sorted(inputs)
    assert inputs[raster].facets["version"]["datasetVersion"] == sha256_file(raster)
    assert inputs[raster].facets["ghsci_input"]["sha256"] == sha256_file(raster)

    # One output per indicator: the density and the two results it divides.
    published = {
        task.node_ref: task.indicator_result_set_id
        for task in phase_tasks(plane, run.id)
        if task.indicator_result_set_id is not None
    }
    assert set(published) == set(POPULATION_DENSITY_SLUGS)
    outputs = {
        output.facets["ghsci_result_set"]["indicator_slug"]: output
        for output in complete.outputs
    }
    assert set(outputs) == set(POPULATION_DENSITY_SLUGS)
    facet = outputs["population_per_sqkm"].facets["ghsci_result_set"]
    assert facet["result_set_id"] == str(published["population_per_sqkm"])
    assert facet["indicator_slug"] == "population_per_sqkm"
    assert facet["methodology"]["policy_sha256"] == policy_sha256(
        resolve_methodology("legacy_v0")
    )
    assert complete.run.facets["ghsci_software"]["versions"]["numpy"]

    second = _apply(backends, plane, tmp_path, "scratch-2", InMemoryLineageEmitter())
    assert second.status == "succeeded"
    first_runs = _ingestion_runs(plane, project_backend, run)
    reused = _ingestion_runs(plane, project_backend, second)
    assert {r.id for r in reused} == {r.id for r in first_runs}, "every loader reused"
    assert {r.phase_run_id for r in reused} == {second.id}
