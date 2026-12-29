"""Tier 3 — the layers manifest: its store, and one entry per layer id.

The materialized manifest store lets ``GET …/layers`` serve from the global DB
without opening the locked per-project DB. Parameterized over the global
backends (``duckdb``, ``postgres``) per
``docs/adr/0003-server-owned-project-workflow.md`` §6.3.

Its entries are layers, not feature types: several can show one composite's bands or
the grid's attributes.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.api.layers_service import (
    LayerManifestEntry,
    MaterializedLayersManifest,
    build_layers_manifest,
    served_manifest,
)
from ghsci.orchestration.rasters import composite_raster_key, current_raster_keys
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.project_config import ProjectRecord
from tests._support.backends import open_backend, open_project
from tests._support.control_plane import CONTROL_PLANE_BACKENDS, control_plane
from tests._support.feature_seed import seed_raster_layer, seed_region_and_cells
from tests._support.grid import LATTICE, write_layer


@pytest.fixture(params=CONTROL_PLANE_BACKENDS)
def backend(request: Any, tmp_path: Any) -> Iterator[Any]:
    with control_plane(request.param, tmp_path) as b:
        yield b


def _manifest(version: str) -> dict[str, Any]:
    """A representative materialized manifest blob (nested layers + choropleth)."""
    return {
        "project_id": "p",
        "scenario_id": None,
        "version": version,
        "has_data": True,
        "layers": [
            {
                "id": "population",
                "type_slug": "grid_cell",
                "name": "Population",
                "count": 42,
                "choropleth_attribute": "population_total",
            }
        ],
        "pipeline_running": False,
        "compute_running": False,
        "data_state": "current",
        "last_run": None,
    }


def _project(backend: Any) -> ProjectId:
    """Create the project row a manifest hangs off and return its id.

    On the SQLite control plane that row is the plane's own project (a declared
    foreign key, ADR 0003 D2); on a global backend it is the edition's anchor,
    which Postgres's foreign key needs and DuckDB keeps as a no-op.
    """
    pid = ProjectId(uuid4())
    if hasattr(backend, "project_anchor"):
        backend.project_anchor.ensure(
            ProjectRecord(
                id=pid,
                codename="manifest-host",
                name="Manifest Host",
                created_at=datetime.now(UTC),
            )
        )
    else:
        backend.project_config.save_draft(
            pid,
            name="Manifest Host",
            codename="manifest-host",
            config={},
            create_if_absent=True,
        )
    return pid


@pytest.mark.contract
def test_put_then_get_roundtrips(backend: Any) -> None:
    pid = _project(backend)
    blob = _manifest("h1")
    backend.project_layers_manifest.put(
        project_id=pid, version="h1", manifest_json=blob
    )
    got = backend.project_layers_manifest.get(pid)
    assert got == blob
    # A returned manifest is a copy: mutating it must not corrupt the store.
    got["layers"].append({"type_slug": "evil"})
    assert backend.project_layers_manifest.get(pid) == _manifest("h1")
    # Re-applying the same config re-puts the same version: last write wins.
    blob["layers"][0]["count"] = 99
    backend.project_layers_manifest.put(
        project_id=pid, version="h1", manifest_json=blob
    )
    assert backend.project_layers_manifest.get(pid) == blob


@pytest.mark.contract
def test_manifest_scoped_per_project(backend: Any) -> None:
    pid_a, pid_b = _project(backend), ProjectId(uuid4())
    backend.project_layers_manifest.put(
        project_id=pid_a, version="h1", manifest_json=_manifest("h1")
    )
    assert backend.project_layers_manifest.get(pid_b) is None
    assert backend.project_layers_manifest.get(pid_a) is not None


@pytest.fixture
def city(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    """A region and two squares, with their people."""
    with open_backend(backend_kind, tmp_path) as home:
        pb = open_project(home).backend
        seed_region_and_cells(pb)
        pb.grid_layers.record_grid(LATTICE)
        _store(pb, "population_total")
        yield pb


def _store(pb: Any, attribute: str) -> None:
    squares = pb.feature.list_current_feature_ids(feature_type_slug="grid_cell")
    write_layer(pb, attribute, dict.fromkeys(squares, 1.0))


def _build(pb: Any) -> tuple[MaterializedLayersManifest, dict[str, LayerManifestEntry]]:
    """The manifest, and its entries by layer id."""
    manifest = build_layers_manifest(pb, project_id=ProjectId(uuid4()))
    by_id = {entry.id: entry for entry in manifest.layers}
    assert len(by_id) == len(manifest.layers)
    return manifest, by_id


def _composite(pb: Any, slug: str, *bands: str) -> None:
    facts = {"path": "/l/cells.tif", "layer_key": "ab" * 32, "bands": list(bands)}
    seed_raster_layer(pb, slug=slug, facts=facts)


@pytest.mark.contract
def test_two_layers_one_composite(city: Any) -> None:
    _composite(city, "s2_hot_season", "ndvi", "ndbi")

    manifest, by_id = _build(city)

    for band, layer_id in enumerate(("heat_ndvi", "heat_ndbi"), start=1):
        assert by_id[layer_id].type_slug == "s2_hot_season"
        assert manifest.raster_keys[layer_id] == composite_raster_key("ab" * 32, band)


@pytest.mark.contract
def test_composite_layer_without_its_band_is_left_out(city: Any) -> None:
    _composite(city, "s2_hot_season", "ndvi")

    manifest, by_id = _build(city)

    assert set(by_id) == {"region", "population", "heat_ndvi"}
    assert set(manifest.raster_keys) == {"population", "heat_ndvi"}


@pytest.mark.contract
def test_temperature_is_drawn_from_the_squares(city: Any) -> None:
    _composite(city, "landsat_hot_season", "lst", "albedo")
    _, before = _build(city)
    assert "heat_lst" not in before  # the image alone draws no temperature

    _store(city, "lst_c")
    manifest, by_id = _build(city)

    assert by_id["heat_lst"].type_slug == "grid_cell"
    assert manifest.raster_keys["heat_lst"] in current_raster_keys(city).keys


@pytest.mark.contract
def test_no_heat_rows_without_heat(city: Any) -> None:
    _, by_id = _build(city)

    assert set(by_id) == {"region", "population"}


@pytest.mark.contract
def test_heat_grid_layers_listed_when_stored(city: Any) -> None:
    _store(city, "pop_density")

    manifest, by_id = _build(city)

    assert set(by_id) == {"region", "population", "heat_pop_density"}
    density = by_id["heat_pop_density"]
    assert (density.type_slug, density.count) == ("grid_cell", 2)
    assert density.unit_label == "people per km²"
    assert density.choropleth_attribute == "pop_density"
    assert manifest.raster_keys["heat_pop_density"] in current_raster_keys(city).keys


@pytest.mark.contract
def test_population_raster_key_matches_published_record(city: Any) -> None:
    manifest, _ = _build(city)

    assert manifest.raster_keys["population"] in current_raster_keys(city).keys


@pytest.mark.contract
def test_only_population_is_served_without_a_raster_file(
    city: Any, tmp_path: Path
) -> None:
    _store(city, "pop_density")
    manifest, by_id = _build(city)
    assert "heat_pop_density" in by_id

    served = served_manifest(manifest, artifact_root=tmp_path / "no-rasters")

    assert {e.id: e.raster_url for e in served.layers} == {
        "region": None,
        "population": None,
    }
