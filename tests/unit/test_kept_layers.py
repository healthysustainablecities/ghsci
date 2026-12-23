"""The satellite layers of a saved snapshot, read back without a scene."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import numpy as np
import pytest
import rasterio
from shapely.geometry import box

from ghsci.launch.run_launcher import resolve_paths
from ghsci.loaders.builtins.greenness import GreennessLoader
from ghsci.loaders.builtins.heat_season import HeatSeasonLoader
from ghsci.loaders.builtins.hot_season import (
    LandsatHotSeasonLoader,
    S2HotSeasonLoader,
)
from ghsci.loaders.builtins.kept_layers import (
    KEPT_NAME,
    KeptNdviYearLoader,
    KeptUrbanHeatLoader,
    use_kept,
)
from ghsci.loaders.builtins.ndvi_year import NdviYearLoader
from ghsci.loaders.builtins.region import RegionLoader
from ghsci.loaders.builtins.urban_heat import CELL_KEYS, UrbanHeatLoader
from ghsci.orchestration import resolve_apply_args
from ghsci.settings.deployment import DeploymentConfig
from ghsci.spatial.geo import reproject
from ghsci.spatial.grid_file import GridWindow, write_grid_file
from ghsci.spatial.lattice import Lattice, cell_square
from ghsci.storage.ids import ProjectId
from ghsci.testing.factories import make_project_config
from ghsci.workflow.launchers import from_kept_files
from tests._support import sentinel2 as s2
from tests._support.duckdb_backend import duckdb_backend

pytestmark = pytest.mark.unit

LATTICE = Lattice(s2.CRS, (200.0, 0.0, 500000.0, 0.0, -200.0, 5000000.0))


def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a kept layer is not searched for")

    monkeypatch.setattr(httpx, "post", refuse)
    monkeypatch.setattr(httpx, "get", refuse)


def _context(tmp_path: Path, **params: Any) -> Any:
    return s2.context(tmp_path).model_copy(update={"params": params})


def test_the_kept_ndvi_is_the_layer_the_snapshot_was_made_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstreams = s2.green_setup(tmp_path, monkeypatch)["upstreams"]
    region = {"region": upstreams["region"]}
    ctx = s2.ndvi_year_context(tmp_path / "first", region=region["region"])
    (made,) = NdviYearLoader().derive(ctx, region).features
    kept = tmp_path / "kept"
    shutil.copytree(Path(made.attributes_json["path"]).parent, kept)
    _no_network(monkeypatch)

    batch = KeptNdviYearLoader().derive(
        _context(
            tmp_path / "second",
            feature_type_id=str(s2.NDVI_YEAR_TYPE_ID),
            folder=str(kept),
            method=made.attributes_json["method"],
            period=made.attributes_json["period"],
            scenes_found=made.attributes_json["scenes_found"],
        ),
        region,
    )

    (again,) = batch.features
    path = Path(again.attributes_json["path"])
    assert path.is_relative_to(tmp_path / "second")
    assert path.read_bytes() == (kept / "ndvi.tif").read_bytes()
    assert again.attributes_json | {"path": ""} == made.attributes_json | {"path": ""}
    assert again.geometry_wkb_hex == made.geometry_wkb_hex
    assert batch.required_artifacts


def test_a_year_without_scenes_stays_without(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstreams = s2.green_setup(tmp_path, monkeypatch)["upstreams"]
    batch = KeptNdviYearLoader().derive(
        _context(
            tmp_path,
            feature_type_id=str(s2.NDVI_YEAR_TYPE_ID),
            folder=str(tmp_path / "absent"),
            method="reviewed",
            period=["2025-01-01", "2026-01-01"],
            scenes_found=0,
        ),
        {"region": upstreams["region"]},
    )
    (feature,) = batch.features
    assert feature.attributes_json["reason"] == "no_scenes"
    assert not batch.required_artifacts


def _cells(*places: tuple[int, int]) -> dict[str, Any]:
    """A region and the cells at ``places``, stored in degrees as a grid's are."""
    squares = [
        reproject(
            box(*cell_square(LATTICE, row, col)), src_crs=s2.CRS, dst_crs="EPSG:4326"
        )
        for row, col in places
    ]
    return {
        "region": s2.upstream(
            "region", [s2.feature("region", "project_region", squares[0])]
        ),
        "raster_grid": s2.upstream(
            "raster_grid",
            [s2.feature("grid_cell", f"px_{i}", sq) for i, sq in enumerate(squares)],
        ),
    }


def _kept_lst(folder: Path) -> None:
    """Three cells of a 2 x 2 window from row 3, column 7: one hot, one without a
    value, one cool; the fourth square is no cell."""
    folder.mkdir()
    write_grid_file(
        folder / "lst_c.tif",
        GridWindow(LATTICE, 3, 7, (2, 2)),
        np.array([[41.25, np.nan], [np.nan, 30.1]]),
        np.array([[1, 2], [0, 1]], dtype="u1"),
    )


def _heat(tmp_path: Path, upstreams: dict[str, Any]) -> Any:
    ctx = _context(
        tmp_path,
        folder=str(tmp_path / "kept"),
        hot_season=["2025-06-01", "2025-09-01"],
    )
    return KeptUrbanHeatLoader().derive(ctx, upstreams)


def test_the_kept_heat_layers_land_on_the_cells_they_were_of(tmp_path: Path) -> None:
    _kept_lst(tmp_path / "kept")
    upstreams = _cells((4, 8), (3, 7), (3, 8))  # not in the file's order

    batch = _heat(tmp_path, upstreams)

    (layer,) = batch.grid_layers
    assert (layer.attribute_key, layer.unit) == ("lst_c", "degC")
    assert layer.feature_ids == [
        c.id for c in upstreams["raster_grid"].applied["features"]
    ]
    np.testing.assert_array_equal(layer.values, [30.1, 41.25, np.nan])
    assert [o.value_text for o in batch.observations] == ["2025-06-01", "2025-09-01"]
    assert set(batch.retired_grid_layers) == set(CELL_KEYS) - {"lst_c"}


@pytest.mark.parametrize(
    "places",
    [
        ((3, 7), (3, 8)),  # a cell of the snapshot is not in the project
        ((3, 7), (3, 8), (4, 7)),  # a square that was no cell
        ((3, 7), (3, 8), (9, 9)),  # outside the file
    ],
)
def test_kept_heat_layers_of_another_grid_are_refused(
    tmp_path: Path, places: tuple[tuple[int, int], ...]
) -> None:
    _kept_lst(tmp_path / "kept")
    with pytest.raises(ValueError, match="another grid"):
        _heat(tmp_path, _cells(*places))


def test_kept_heat_layers_of_a_shifted_grid_are_refused(tmp_path: Path) -> None:
    folder = tmp_path / "kept"
    _kept_lst(folder)
    with rasterio.open(folder / "lst_c.tif", "r+") as dst:
        a, b, c, d, e, f = dst.transform[:6]
        dst.transform = rasterio.Affine(a, b, c + 60, d, e, f)
    with pytest.raises(ValueError, match="another grid"):
        _heat(tmp_path, _cells((4, 8), (3, 7), (3, 8)))


PLAN: list[type] = [
    RegionLoader,
    NdviYearLoader,
    GreennessLoader,
    HeatSeasonLoader,
    LandsatHotSeasonLoader,
    S2HotSeasonLoader,
    UrbanHeatLoader,
]
PARAMS: dict[str, dict[str, Any]] = {
    "region": {"buffer_m": 0.0},
    "ndvi_year": {"feature_type_id": str(s2.NDVI_YEAR_TYPE_ID), "year": 2025},
    "greenness": {},
    "heat_season": {"year": 2025},
    "landsat_hot_season": {},
    "s2_hot_season": {},
    "urban_heat": {"method": "reviewed"},
}


def test_a_plan_with_kept_layers_reads_no_scenes(tmp_path: Path) -> None:
    facts = {
        "ndvi_year": {"period": ["a", "b"], "method": "reviewed", "scenes_found": 3},
        "urban_heat": {"hot_season": ["2025-06-01", "2025-09-01"]},
    }
    (tmp_path / KEPT_NAME).write_text(json.dumps(facts))

    classes, params = use_kept(PLAN, PARAMS, tmp_path)

    assert classes == [
        RegionLoader,
        KeptNdviYearLoader,
        GreennessLoader,
        KeptUrbanHeatLoader,
    ]
    assert params["ndvi_year"] == {
        "feature_type_id": str(s2.NDVI_YEAR_TYPE_ID),
        "folder": str(tmp_path / "ndvi_year"),
        **facts["ndvi_year"],
    }
    assert params["urban_heat"] == {
        "folder": str(tmp_path / "urban_heat"),
        **facts["urban_heat"],
    }
    assert "heat_season" not in params


def test_a_layer_the_snapshot_lacks_is_not_planned(tmp_path: Path) -> None:
    (tmp_path / KEPT_NAME).write_text("{}")
    classes, params = use_kept(PLAN, PARAMS, tmp_path)
    assert classes == [RegionLoader]
    assert set(params) == {"region"}


def test_only_a_project_with_kept_files_runs_from_them(tmp_path: Path) -> None:
    deployment = DeploymentConfig.model_validate(
        {
            "storage": {
                "data_dir": str(tmp_path),
                "uploads_dir": str(tmp_path / "uploads"),
                "uploads_max_size_bytes": 10,
            }
        }
    )
    pid = ProjectId(uuid4())
    source = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    source.app.state.deployment = deployment

    paths = resolve_paths(source, pid)
    assert from_kept_files(paths) == paths

    kept = tmp_path / "artifacts" / str(pid) / "kept"
    kept.mkdir(parents=True)
    (kept / KEPT_NAME).write_text("{}")
    paths = from_kept_files(paths)
    assert paths.uploads_dir == kept
    # what was let in once is not measured again
    assert paths.uploads_max_size_bytes is None


def test_the_plan_of_a_run_from_kept_files(tmp_path: Path) -> None:
    (tmp_path / KEPT_NAME).write_text("{}")
    with duckdb_backend(tmp_path / "db") as db:
        args = resolve_apply_args(
            make_project_config(),
            db.open_project_backend(ProjectId(uuid4())),
            kept_layers=tmp_path,
        )
    assert UrbanHeatLoader not in args.loader_classes
    assert NdviYearLoader not in args.loader_classes
    assert RegionLoader in args.loader_classes
