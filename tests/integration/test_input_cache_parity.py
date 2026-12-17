"""Cached and uncached input resolution are indistinguishable downstream.

Runs the same indicator against the same prepared data through a cache-backed
worker and a cache-less worker: the input fingerprint (the scientific
identity of the computation) and the persisted result values must be
identical. If the cache ever leaked stale or reshaped data, the fingerprint
or the rows would diverge.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators._input_cache import RunScopedInputCache
from ghsci.indicators.worker import IndicatorWorker
from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_population_source, make_project_config
from tests._support.control_plane import seed_project
from tests._support.duckdb_backend import duckdb_backend
from tests._support.indicator_results import stored_values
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
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        yield global_backend, project_backend, project_id


@pytest.mark.integration
def test_cached_and_uncached_workers_agree_on_fingerprint_and_values(
    backends: tuple[Any, Any, ProjectId], plane: SqliteControlPlane, tmp_path: Path
) -> None:
    global_backend, project_backend, project_id = backends
    config = make_project_config(
        name="cache parity",
        codename="cache-parity",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    seed_project(plane.project_config, project_id, config)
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

    def run(worker: IndicatorWorker) -> Any:
        # ``population_per_sqkm`` divides two stored results: compute them first.
        for upstream in POPULATION_DENSITY_SLUGS[:-1]:
            assert worker.run_indicator(upstream).status == "succeeded"
        return worker.run_indicator("population_per_sqkm")

    cached_worker = IndicatorWorker(
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "scratch-c",
        code_version="test",
        input_cache=RunScopedInputCache(),
    )
    cached_rs = run(cached_worker)
    assert cached_rs.status == "succeeded"

    uncached_worker = IndicatorWorker(
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snap.id,
        registry=indicator_registry,
        scratch_dir=tmp_path / "scratch-u",
        code_version="test",
    )
    # Identical inputs → the uncached worker computes the SAME fingerprint and
    # its duplicate guard returns the cached worker's very result_set: exact
    # scientific-identity parity, not merely similar values.
    uncached_rs = run(uncached_worker)
    assert uncached_rs.input_fingerprint == cached_rs.input_fingerprint
    assert uncached_rs.id == cached_rs.id

    # 0.2°×0.2° region over 0.05° pixels → 16 grid cells.
    assert len(stored_values(project_backend, cached_rs)) == 16
