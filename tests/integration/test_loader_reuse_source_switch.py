"""Switching the population source and back must not serve the other source's data.

A canonical (Standard grid) population grid keeps the SAME cells whatever the
source: ids are derived from the lattice, and change-aware writes leave unchanged
cells alone. Only the population observations differ. The loader manifest used to
digest only the cells, so after A -> B -> A the identity of run A matched again,
the manifest "validated", and B's population was rehydrated under A's name — a
project configured with GHSL reporting WorldPop's numbers.

Run against every storage engine: the digests are computed by each adapter.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.settings import RegionFromBounds
from ghsci.storage.ids import ProjectId
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_population_source, make_project_config
from tests._support.backends import CONTRACT_BACKENDS, open_backend
from tests._support.control_plane import seed_project
from tests._support.progress import plane_progress
from tests._support.real_chain import (
    build_real_orchestrator,
    seed_real_chain_backend,
    write_population_raster,
)

# ~2 km square at the Mollweide origin; the rasters cover it with a margin, on the
# 100 m lattice, so the canonical allocation is the exact block-sum path.
_BBOX = (0.0, 0.0, 0.02, 0.02)
_RASTER = {
    "shape": (60, 60),
    "origin": (-3000.0, 3000.0),
    "pixel": 100.0,
    "crs": "ESRI:54009",
}
_CANONICAL = {
    "grid_method": "canonical",
    "active_grid_name": "g1_mollweide_100m",
    "dataset_id": "ghs_pop_2023a",
    "value_semantics": "count",
    "nodata_policy": "zero",
}


@pytest.fixture(params=CONTRACT_BACKENDS)
def backends(
    request: pytest.FixtureRequest, tmp_path: Path, plane: SqliteControlPlane
) -> Iterator[tuple[Any, Any, ProjectId, SqliteControlPlane]]:
    with open_backend(request.param, tmp_path) as global_backend:
        project_id = ProjectId(uuid4())
        yield (
            global_backend,
            global_backend.open_project_backend(project_id),
            project_id,
            plane,
        )


def _apply(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane],
    raster: Path,
    scratch: Path,
    *,
    bbox: tuple[float, float, float, float] = _BBOX,
    expect: str = "succeeded",
) -> None:
    global_backend, project_backend, project_id, plane = backends
    config = make_project_config(
        name="source switch",
        codename="source-switch",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    global_backend.project_anchor.ensure(
        seed_project(plane.project_config, project_id, config)
    )
    snapshot = plane.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    final = build_real_orchestrator(
        global_backend=plane_progress(plane, project_id),
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snapshot.id,
        seeded=seed_real_chain_backend(project_backend),
        raster_path=raster,
        scratch_dir=scratch,
        bbox=bbox,
        with_indicator=False,
        raster_grid_params=_CANONICAL,
    ).run()
    assert final.status == expect


def _population(project_backend: Any) -> dict[str, float | None]:
    """``source_record_ref`` -> current population, read through the ports."""
    cells = {
        c.id: c.source_record_ref
        for c in project_backend.feature.list_current_features(
            feature_type_slug="grid_cell"
        )
    }
    return {
        cells[o.feature_id]: o.value_numeric
        for o in project_backend.observation.list_current_observations(
            attribute_key="population_total", feature_type_slug="grid_cell"
        )
        if o.feature_id in cells
    }


@pytest.mark.integration
def test_returning_to_an_earlier_source_restores_its_population(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane], tmp_path: Path
) -> None:
    _, project_backend, _, _ = backends
    source_a = write_population_raster(tmp_path / "a.tif", base=1.0, **_RASTER)
    source_b = write_population_raster(tmp_path / "b.tif", base=5000.0, **_RASTER)

    _apply(backends, source_a, tmp_path / "scratch-1")
    first = _population(project_backend)
    assert first and all(v is not None for v in first.values())

    _apply(backends, source_b, tmp_path / "scratch-2")
    second = _population(project_backend)
    assert set(second) == set(first), "same lattice whatever the source"
    assert second != first, "fixture must give the two sources different values"

    _apply(backends, source_a, tmp_path / "scratch-3")
    third = _population(project_backend)

    # THE gate: back on source A, the grid holds A's population again — not B's.
    assert third == first


@pytest.mark.integration
def test_the_data_page_describes_the_source_the_store_holds_after_a_return_trip(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane], tmp_path: Path
) -> None:
    """The Data page lists the assets of the run that most recently settled for each
    source. A reused run is never re-completed by a no-op reuse, so after A -> B -> A
    the newest settled run was B's: the page kept naming B's file, sha256, citation and
    vintage for A's data. The runner now re-completes a reused run whenever it writes
    the store from it again (here, because B had overwritten it)."""
    from ghsci.api.routes.assets import _current_rows

    _, project_backend, _, _ = backends
    source_a = write_population_raster(tmp_path / "a.tif", base=1.0, **_RASTER)
    source_b = write_population_raster(tmp_path / "b.tif", base=5000.0, **_RASTER)

    def current_files() -> set[str]:
        listed = project_backend.file_asset.list_assets(zone=None)
        runs = {
            run.id: run
            for run in project_backend.ingestion_run.list_by_ids(
                [row.ingestion_run_id for row in listed if row.ingestion_run_id]
            )
        }
        return {Path(row.storage_uri).name for row in _current_rows(listed, runs)}

    _apply(backends, source_a, tmp_path / "scratch-1")
    assert "a.tif" in current_files()
    _apply(backends, source_b, tmp_path / "scratch-2")
    assert "b.tif" in current_files() and "a.tif" not in current_files()

    _apply(backends, source_a, tmp_path / "scratch-3")

    assert "a.tif" in current_files() and "b.tif" not in current_files()


@pytest.mark.integration
def test_a_reverted_region_after_a_failed_run_gets_its_cells_contained_again(
    backends: tuple[Any, Any, ProjectId, SqliteControlPlane], tmp_path: Path
) -> None:
    """The grid's ``spatial_containment`` edges point at the analysis region. Editing
    the region retires it (and the edges); a run that then FAILS inside the grid loader
    leaves the edges unwritten; reverting the edit re-derives the region under a fresh
    id. The grid loader's identity, cells and observations were all unchanged, so its
    manifest "validated" and it was rehydrated: no edge to the new region was ever
    written, the reporting scope read EMPTY, and every grid-grain result, map tile and
    rollup that filters on it saw no cells, with the project reading "current".
    """
    from ghsci.indicators.reporting_scope import reporting_scope_feature_ids

    _, project_backend, _, _ = backends
    source = write_population_raster(tmp_path / "a.tif", base=1.0, **_RASTER)

    _apply(backends, source, tmp_path / "scratch-1")
    contained = reporting_scope_feature_ids(project_backend, "grid_cell")
    assert contained, "the fixture must give the region some cells"

    # A region that outruns the raster: the grid loader fails after the region committed.
    _apply(
        backends,
        source,
        tmp_path / "scratch-2",
        bbox=(0.0, 0.0, 0.05, 0.05),
        expect="failed",
    )
    _apply(backends, source, tmp_path / "scratch-3")

    assert reporting_scope_feature_ids(project_backend, "grid_cell") == contained
