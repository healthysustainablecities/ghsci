"""The heat inputs through real re-applies.

``UrbanHeatLoader`` writes observations only, on features other loaders keep, and reuse
skips ``derive``: what it reads there has to be in the key, or new imagery goes unseen.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from ghsci.imagery import planetary
from ghsci.indicators import indicator_registry
from ghsci.loaders.builtins.raster_grid import RasterGridLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver.apply_provisioning import provision_apply
from ghsci.storage.ids import ProjectId
from ghsci.testing import make_project_config
from tests._support import sentinel2 as s2
from tests._support.duckdb_backend import duckdb_backend
from tests._support.real_chain import write_population_raster

_ON = make_project_config()


@pytest.fixture
def backends(tmp_path: Path) -> Iterator[tuple[Any, Any, ProjectId]]:
    project_id = ProjectId(uuid4())
    with duckdb_backend(tmp_path) as global_backend:
        project_backend = global_backend.open_project_backend(project_id)
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        yield global_backend, project_backend, project_id


def _apply(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    scratch: str,
    expect: str = "succeeded",
) -> None:
    global_backend, project_backend, project_id = backends
    global_backend.project_config.save_intent(project_id, _ON)
    snapshot = global_backend.project_config.create_snapshot(
        project_id, _ON, source="api", code_version="test"
    )
    with project_backend.unit_of_work():
        provisioned = provision_apply(_ON, project_backend)
    ft, src = provisioned.feature_type_ids, provisioned.sources
    west, south, east, north = s2.utm_box(0, 400).bounds
    raster = write_population_raster(
        tmp_path / "pop.tif",
        shape=(2, 2),
        origin=(west, north),
        pixel=max(east - west, north - south) / 2,
    )
    run = Orchestrator(
        global_backend=global_backend,
        project_backend=project_backend,
        project_id=project_id,
        config_snapshot_id=snapshot.id,
        scratch_dir=tmp_path / scratch,
        code_version="test",
        loader_classes=[RegionLoader, RasterGridLoader, UrbanHeatLoader],
        indicator_slugs=[],
        sources={role: src[role] for role in ("region", "raster_grid", "urban_heat")},
        params_by_role={
            "region": {
                "bounds": {"bbox": (west, south, east, north)},
                "feature_type_id": str(ft["region"]),
                "buffer_m": 0.0,
            },
            "raster_grid": {
                "feature_type_id": str(ft["grid_cell"]),
                "source_path": str(raster),
                "attribute_key": "population_total",
                "unit": "people",
                "validate_as_cog": False,
            },
            "urban_heat": {
                "year": 2025,
                "season": "fixed",
                "scale_m": 200.0,
                "metric_crs": s2.CRS,
            },
        },
    ).run()
    assert run.status == expect


@pytest.mark.integration
def test_an_identical_reapply_writes_nothing_and_a_new_scene_rebuilds(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _ = backends
    scenes = s2.scenes(tmp_path)
    catalogue = {
        "sentinel-2-c1-l2a": scenes[-1:],
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    searches: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "post", s2.fake_search([], searches, catalogue))
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    s2.static_layers(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "first")

    applies: list[Any] = []
    apply = project_backend.apply_curated_write_batch

    def counted(batch: Any) -> Any:
        applies.append(batch)
        return apply(batch)

    monkeypatch.setattr(project_backend, "apply_curated_write_batch", counted)

    searches.clear()
    _apply(backends, tmp_path, "again")
    assert applies == []
    assert len(searches) == 2  # each sensor is asked once, reused or not

    catalogue["sentinel-2-c1-l2a"] = scenes
    _apply(backends, tmp_path, "new-scene")
    assert len(applies) == 1 and applies[0].observations
    assert applies[0].details_json["sentinel2_scene_ids"] == ["S2A_a", "S2B_b"]

    # a copy of GRDI put on the server after the first run is seen, not skipped
    s2.grdi_copy(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "grdi")
    assert len(applies) == 2
    assert {"shdi", "imr"} <= set(applies[1].details_json["keys_written"])


def _current_keys(project_backend: Any) -> set[str]:
    rows = project_backend.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    return {row.attribute_key for row in rows}


@pytest.mark.integration
def test_a_sensor_that_finds_nothing_retires_what_it_wrote(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, project_backend, _ = backends
    catalogue = {
        "sentinel-2-c1-l2a": s2.scenes(tmp_path),
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    monkeypatch.setattr(httpx, "post", s2.fake_search([], [], catalogue))
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    s2.static_layers(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "first")
    assert {"lst_c", "ndvi_hot"} <= _current_keys(project_backend)

    catalogue["landsat-c2-l2"] = []
    _apply(backends, tmp_path, "no-landsat")
    keys = _current_keys(project_backend)
    assert not {"lst_c", "albedo"} & keys
    assert "ndvi_hot" in keys


def _unreachable(url: str, *, json: dict[str, Any], timeout: float) -> httpx.Response:
    raise httpx.ConnectError("the catalogue is down")


def _current_values(project_backend: Any) -> dict[tuple[Any, str], Any]:
    rows = project_backend.observation.list_current_observations(
        feature_type_slug="grid_cell"
    )
    return {(row.feature_id, row.attribute_key): row.value_numeric for row in rows}


@pytest.mark.integration
def test_an_outage_keeps_the_values_and_costs_the_next_run_nothing(
    backends: tuple[Any, Any, ProjectId],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every project measures heat, so a catalogue being down must not fail a run."""
    _, project_backend, _ = backends
    catalogue = {
        "sentinel-2-c1-l2a": s2.scenes(tmp_path),
        "landsat-c2-l2": [s2.landsat_scene(tmp_path)],
    }
    search = s2.fake_search([], [], catalogue)
    monkeypatch.setattr(httpx, "post", search)
    monkeypatch.setattr(planetary, "signed", lambda href: href)
    s2.static_layers(tmp_path, monkeypatch)
    _apply(backends, tmp_path, "good")
    values = _current_values(project_backend)
    assert {"lst_c", "ndvi_hot"} <= {key for _, key in values}

    applies: list[Any] = []
    apply = project_backend.apply_curated_write_batch

    def counted(batch: Any) -> Any:
        applies.append(batch)
        return apply(batch)

    monkeypatch.setattr(project_backend, "apply_curated_write_batch", counted)

    monkeypatch.setattr(httpx, "post", _unreachable)
    _apply(backends, tmp_path, "outage", expect="partial_success")
    assert applies == []
    assert _current_values(project_backend) == values

    monkeypatch.setattr(httpx, "post", search)
    _apply(backends, tmp_path, "back")
    assert applies == []
    assert _current_values(project_backend) == values
