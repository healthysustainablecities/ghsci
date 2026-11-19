"""Tier 4 (network-gated) — the urban-heat inputs from the real sources for Las Palmas,
whose season and levels the parity study measured (E5, E6): July to October, 39 °C. Its
zones are the same map's as the reference run's, so most of its ranks must be the same.

The cells are the reference run's 1 km cells, on legacy's lattice.

Olomouc has Landsat's fixed gaps over dry land (84 % of its pixels): its hole cells stay
blank, and count 0 in the share of people with an index. A region under 25 km², where
legacy switches to a 100 m grid, keeps the 1 km squares here and still writes values
(design of 2026-11-13, proofs 6 and 7).
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
from shapely.geometry import box

from ghsci.imagery.zonal import band_means
from ghsci.indicators.builtins import urban_heat as heat
from ghsci.indicators.builtins._params import HeatIndexParams
from ghsci.loaders.builtins import _grdi
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
from ghsci.loaders.types import CuratedWriteBatch
from tests._support import sentinel2 as s2

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="reads CHELSA, a season of Landsat from Planetary Computer and of "
        "Sentinel-2 from Earth Search, the zone map from Zenodo and the age structure "
        "from WorldPop; set GHSCI_NET_TESTS=1 to run",
    ),
]

FIXTURES = Path(__file__).parents[1] / "fixtures" / "legacy_ee"
CTX = SimpleNamespace(methodology=SimpleNamespace(grid_cell_min_inside=0.1))


@pytest.fixture(scope="module")
def downloads(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One download cache for the module: a country's age files and an image block are
    fetched once."""
    return tmp_path_factory.mktemp("downloads")


def _derive(
    tmp_path: Path, downloads: Path, region: Any, cells: list[Any], **params: Any
) -> tuple[CuratedWriteBatch, list[Any]]:
    """The loader on ``region`` and ``cells`` (EPSG:4326), and the cells' features."""
    features = [
        s2.feature("grid_cell", f"cell_{i}", geometry)
        for i, geometry in enumerate(cells)
    ]
    upstreams = {
        "region": s2.upstream(
            "region", [s2.feature("region", "project_region", region)]
        ),
        "raster_grid": s2.upstream("raster_grid", features),
    }
    context = s2.context(tmp_path, cache_dir=downloads, **params)
    return UrbanHeatLoader().derive(context, upstreams), features


def _by_cell(batch: CuratedWriteBatch, key: str) -> dict[Any, float | None]:
    return {
        o.feature_id: o.value_numeric
        for o in batch.observations
        if o.attribute_key == key
    }


def test_las_palmas_has_its_season_and_its_levels(
    tmp_path: Path, downloads: Path
) -> None:
    region = gpd.read_file(FIXTURES / "lp_inputs.gpkg", layer="region")
    reference = gpd.read_file(FIXTURES / "lp_R-A.gpkg", layer="guhvi_lcz")
    batch, features = _derive(
        tmp_path,
        downloads,
        region.to_crs(4326).geometry.iloc[0],
        list(reference.to_crs(4326).geometry),
        metric_crs="EPSG:5635",
    )

    details = batch.details_json
    assert details["hot_season"] == ["2025-07-01", "2025-11-01"]
    assert len(details["landsat_scene_ids"]) >= 25
    assert len(details["sentinel2_scene_ids"]) >= 25
    assert set(details["keys_written"]) - set(_grdi.LAYERS) == {
        "lst_c",
        "albedo",
        "ndvi_hot",
        "ndbi",
        "pop_density",
        "heat_land_share",
        "lcz_rank",
        "popv_pct",
        "cdr",
    }
    assert details["worldpop"]["countries"] == ["ESP"]

    def mean(key: str) -> float:
        values = [o.value_numeric for o in batch.observations if o.attribute_key == key]
        assert len(values) == len(features)
        return float(np.nanmean(np.array(values, float)))

    assert 35 < mean("lst_c") < 45
    assert 0.1 < mean("albedo") < 0.25
    assert -0.1 < mean("ndvi_hot") < 0.5
    assert -0.4 < mean("ndbi") < 0.3
    assert 15 < mean("popv_pct") < 35
    assert 10 < mean("cdr") < 30

    legacy = reference["remapped"].to_numpy(float)
    ranks = np.array(
        [o.value_numeric for o in batch.observations if o.attribute_key == "lcz_rank"],
        float,
    )
    assert np.mean(ranks == legacy) > 0.8


def _exposure(batch: CuratedWriteBatch, features: list[Any]) -> dict[Any, float]:
    """The exposure score of each cell that has one, by the indicator's own kernel."""
    found = _by_cell(batch, "lst_c")
    inputs = {
        "lst_c": {cell: value for cell, value in found.items() if value is not None},
        "heat_land_share": {
            cell: value
            for cell, value in _by_cell(batch, "heat_land_share").items()
            if value is not None
        },
        "inside": {feature.id: 1.0 for feature in features},
    }
    scored = heat.urban_heat_exposure_index(CTX, inputs, HeatIndexParams())
    return dict(zip(scored.feature_ids, scored.values, strict=True))


def test_olomouc_leaves_its_hole_cells_blank(tmp_path: Path, downloads: Path) -> None:
    region = gpd.read_file(FIXTURES / "olo_inputs.gpkg", layer="region").to_crs(4326)
    reference = gpd.read_file(FIXTURES / "olo_R-A.gpkg", layer="guhvi_ndvi")
    batch, features = _derive(
        tmp_path,
        downloads,
        region.geometry.union_all(),
        list(reference.to_crs(4326).geometry),
    )
    rows = [o for o in batch.observations if o.attribute_key == "lst_c"]
    assert len(rows) == len(features)
    blank = {o.feature_id for o in rows if o.value_numeric is None}
    valued = {o.feature_id for o in rows if o.value_numeric is not None}
    print(f"\nolo: {len(blank)} of {len(rows)} cells have no temperature")
    assert blank and valued
    assert all(o.quality_flag == "null" for o in rows if o.feature_id in blank)
    # no temperature, so no exposure score; the index needs all three sub-indices, so
    # at most the cells with one have an index, and a hole cell counts 0
    exposure = _exposure(batch, features)
    assert set(exposure) == valued
    measured = heat.pct_urban_heat_guhvi_measured(
        CTX, {"index": exposure, "inside": {f.id: 1.0 for f in features}}, None
    )
    share = dict(zip(measured.feature_ids, measured.values, strict=True))
    assert all(share[cell] == 0.0 for cell in blank)
    assert all(share[cell] == 100.0 for cell in valued)


def test_a_region_under_25_km2_writes_values(tmp_path: Path, downloads: Path) -> None:
    city = gpd.read_file(FIXTURES / "lp_inputs.gpkg", layer="region")
    utm = city.to_crs(32628).geometry.union_all()
    x, y = (round(v, -3) for v in utm.representative_point().coords[0])
    cells = gpd.GeoSeries(
        [
            box(x + 1000 * i, y + 1000 * j, x + 1000 * (i + 1), y + 1000 * (j + 1))
            for i in range(-2, 2)
            for j in range(-2, 2)
        ],
        crs=32628,
    )
    region = gpd.GeoSeries([box(x - 2000, y - 2000, x + 2000, y + 2000)], crs=32628)
    batch, features = _derive(
        tmp_path,
        downloads,
        region.to_crs(4326).iloc[0],
        list(cells.to_crs(4326)),
    )
    assert batch.details_json["scale_m"] == 1000.0
    for key in ("lst_c", "albedo", "ndvi_hot", "ndbi", "lcz_rank"):
        values = [v for v in _by_cell(batch, key).values() if v is not None]
        assert len(values) >= len(features) // 2, key
    # the cells still score against each other: the range is the region's own
    scores = _exposure(batch, features)
    assert len(scores) >= len(features) // 2
    assert min(scores.values()) == 0.0 and max(scores.values()) == 100.0


def test_las_palmas_grdi_is_the_reference_runs() -> None:
    root = _grdi.directory()
    if _grdi.missing_files(root):
        pytest.skip("needs a GRDI copy under GHSCI_STORAGE__REFERENCE_DIR")
    region = gpd.read_file(FIXTURES / "lp_inputs.gpkg", layer="region").to_crs(4326)
    layers = _grdi.read(root, region.geometry.iloc[0].bounds)
    assert layers is not None
    for column, (key, tolerance) in enumerate((("shdi", 5.0), ("imr", 0.01))):
        reference = gpd.read_file(FIXTURES / "lp_R-A.gpkg", layer=f"guhvi_{key}")
        cells = list(reference.to_crs(4326).geometry)
        values = band_means(*layers, cells)[:, column]
        errors = values - reference["b1"].to_numpy(float)
        assert np.sqrt(np.nanmean(errors**2)) < tolerance
