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
from ghsci.testing import make_population_source, make_project_config
from tests._support.backends import CONTRACT_BACKENDS, open_backend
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
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, Any, ProjectId]]:
    with open_backend(request.param, tmp_path) as global_backend:
        project_id = ProjectId(uuid4())
        yield (
            global_backend,
            global_backend.open_project_backend(project_id),
            project_id,
        )


def _apply(backends: tuple[Any, Any, ProjectId], raster: Path, scratch: Path) -> None:
    global_backend, project_backend, project_id = backends
    config = make_project_config(
        name="source switch",
        codename="source-switch",
        region=RegionFromBounds(bbox=(0.0, 0.0, 1.0, 1.0)),
        population=make_population_source(
            preset="ghs_pop_2023a", params={"year": 2020}
        ),
    )
    global_backend.project_config.save_intent(project_id, config)
    snapshot = global_backend.project_config.create_snapshot(
        project_id, config, source="api", code_version="test"
    )
    final = build_real_orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snapshot.id,
        seeded=seed_real_chain_backend(project_backend),
        raster_path=raster,
        scratch_dir=scratch,
        bbox=_BBOX,
        with_indicator=False,
        raster_grid_params=_CANONICAL,
    ).run()
    assert final.status == "succeeded"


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
    backends: tuple[Any, Any, ProjectId], tmp_path: Path
) -> None:
    _, project_backend, _ = backends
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
