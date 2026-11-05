"""Tier 4 (network-gated) — the urban-heat inputs from the real sources for Las Palmas,
whose season and levels the parity study measured (E5, E6): July to October, 39 °C. Its
zones are the same map's as the reference run's, so most of its ranks must be the same.

The cells are the reference run's 1 km cells, on legacy's lattice.
"""

from __future__ import annotations

import os
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest

from ghsci.imagery.zonal import band_means
from ghsci.loaders.builtins import _grdi
from ghsci.loaders.builtins.urban_heat import UrbanHeatLoader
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


def test_las_palmas_has_its_season_and_its_levels(tmp_path: Path) -> None:
    region = gpd.read_file(FIXTURES / "lp_inputs.gpkg", layer="region")
    reference = gpd.read_file(FIXTURES / "lp_R-A.gpkg", layer="guhvi_lcz")
    cells = reference.to_crs(4326)
    features = [
        s2.feature("grid_cell", f"cell_{i}", geometry)
        for i, geometry in enumerate(cells.geometry)
    ]
    upstreams = {
        "region": s2.upstream(
            "region",
            [
                s2.feature(
                    "region", "project_region", region.to_crs(4326).geometry.iloc[0]
                )
            ],
        ),
        "raster_grid": s2.upstream("raster_grid", features),
    }
    batch = UrbanHeatLoader().derive(
        s2.context(tmp_path, metric_crs="EPSG:5635"), upstreams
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
