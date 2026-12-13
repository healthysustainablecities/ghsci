"""Heat's own inputs besides imagery, per route (``ghsci.imagery.heat_inputs``)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import shapely
from shapely.geometry import box, mapping

from ghsci.imagery import heat_inputs, legacy_grid, legacy_heat_inputs
from ghsci.spatial.geo import reproject

pytestmark = pytest.mark.unit

CRS = "EPSG:32632"
REGION = box(400_000, 5_000_000, 403_000, 5_003_000)
BUFFER = REGION.buffer(1600)


def _grids() -> dict[str, Any]:
    return legacy_grid.grids(REGION, BUFFER, CRS)


def _constant(grids: dict[str, Any], value: float) -> dict[str, Any]:
    return {
        name: (np.full(p.x.shape, value), np.ones(p.x.shape))
        for name, p in grids.items()
    }


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        legacy_heat_inputs, "zone_rank", lambda grids, lon: _constant(grids, 5.0)
    )
    monkeypatch.setattr(
        legacy_heat_inputs,
        "deprivation",
        lambda files, grids: {key: _constant(grids, 40.0) for key in files},
    )
    monkeypatch.setattr(
        legacy_heat_inputs,
        "ages",
        lambda bands, profile, grids: (_constant(grids, 12.0), _constant(grids, 30.0)),
    )


def _water(tmp_path: Path, cell: Any) -> str:
    """A water polygon over the west half of ``cell`` (a metric square)."""
    west, south, east, north = cell.bounds
    half = reproject(
        box(west, south, (west + east) / 2, north), src_crs=CRS, dst_crs="EPSG:4326"
    )
    path = tmp_path / "water.geojson"
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {"type": "Feature", "properties": {}, "geometry": mapping(half)}
                ],
            }
        )
    )
    return str(path)


@pytest.mark.usefixtures("stubbed")
def test_open_inputs_gather_every_input(tmp_path: Path) -> None:
    grids = _grids()
    squares = grids["cells"].squares()
    inside = shapely.within(squares, REGION)
    row, col = np.argwhere(inside)[0]
    found = heat_inputs.open_inputs(
        grids,
        REGION,
        9.0,
        ages=(np.zeros((4, 1, 1), np.float32), {}),
        grdi={"shdi": Path("shdi.tif"), "imr": Path("imr.tif")},
        water=_water(tmp_path, squares[row, col]),
    )
    assert set(found.layers) == {"lcz", "popv", "cdr", "shdi", "imr"}
    assert set(found.layers["popv"]) == {"cells", "lattice"}
    assert found.land[row, col] == pytest.approx(50.0, abs=1e-6)
    others = inside.copy()
    others[row, col] = False
    assert np.allclose(found.land[others], 100.0)
    assert found.ranges is None
    assert found.details == {
        "lcz": "zenodo",
        "ages": "worldpop_r2025a",
        "grdi": True,
        "land_share": "osm_water_polygons",
    }


RANGES = {"lst": (20.0, 40.0), "lcz": (1.0, 17.0), "popv": None}


def _half_water(cell: Any) -> dict[str, Any]:
    west, south, east, north = cell.bounds
    half = reproject(
        box(west, south, (west + east) / 2, north), src_crs=CRS, dst_crs="EPSG:4326"
    )
    return {
        "type": "FeatureCollection",
        "features": [{"type": "Feature", "properties": {}, "geometry": mapping(half)}],
    }


@pytest.fixture
def earth_engine(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from ghsci.imagery import heat_ee

    grids = _grids()
    squares = grids["cells"].squares()
    row, col = np.argwhere(shapely.within(squares, REGION))[0]

    def inputs(ids: Any, raster_grids: Any, dest: Path, region: Any) -> list[str]:
        assert set(raster_grids) == {"cells", "lattice"}
        assert region == "region"
        keys = ("lcz", "popv", "cdr", "shdi", "imr")
        quarter = {
            name: (np.ones(p.x.shape), np.full(p.x.shape, 0.25))
            for name, p in grids.items()
        }
        return legacy_grid.write_grids(
            {**{k: _constant(grids, 3.0) for k in keys}, "region": quarter},
            grids,
            dest,
        )

    monkeypatch.setattr(heat_ee, "inputs", inputs)
    monkeypatch.setattr(heat_ee, "water", lambda g: _half_water(squares[row, col]))
    monkeypatch.setattr(heat_ee, "ranges", lambda window, g, ids, scale: RANGES)
    return {"grids": grids, "cell": (row, col)}


def _ee_inputs(earth_engine: dict[str, Any], tmp_path: Path) -> Any:
    return heat_inputs.ee_inputs(
        SimpleNamespace(region="region"),
        {"lcz": ["a"], "worldpop": ["b"]},
        earth_engine["grids"],
        REGION,
        tmp_path,
        window=("2025-05-01", "2025-09-01"),
        scale_m=1000.0,
    )


def test_ee_inputs_take_ranges_from_earth_engine(
    earth_engine: dict[str, Any], tmp_path: Path
) -> None:
    found = _ee_inputs(earth_engine, tmp_path)
    assert found.ranges == RANGES
    assert set(found.layers) == {"lcz", "popv", "cdr", "shdi", "imr"}
    values, mask = found.layers["imr"]["lattice"]
    assert np.all(values == 3.0) and np.all(mask == 1.0)
    assert found.details == {
        "lcz": "earth_engine",
        "ages": "worldpop_gp_100m",
        "grdi": True,
        "land_share": "guhvi_coastlines",
    }


def test_ee_inputs_weigh_by_earth_engines_region_mask(
    earth_engine: dict[str, Any], tmp_path: Path
) -> None:
    found = _ee_inputs(earth_engine, tmp_path)
    assert set(found.region_shares) == {"cells", "lattice"}
    assert np.all(found.region_shares["cells"] == 0.25)


def test_ee_land_share_uses_the_coastlines(
    earth_engine: dict[str, Any], tmp_path: Path
) -> None:
    found = _ee_inputs(earth_engine, tmp_path)
    assert found.land[earth_engine["cell"]] == pytest.approx(50.0, abs=1e-6)


@pytest.mark.usefixtures("stubbed")
def test_missing_inputs_are_left_out(tmp_path: Path) -> None:
    found = heat_inputs.open_inputs(
        _grids(),
        REGION,
        9.0,
        ages=None,
        grdi=None,
        water=_water(tmp_path, box(0, 0, 1, 1)),
    )
    assert set(found.layers) == {"lcz"}
    assert found.details["ages"] is None
    assert found.details["grdi"] is False
