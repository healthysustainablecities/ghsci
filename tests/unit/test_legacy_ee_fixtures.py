"""The ``legacy_ee`` profile against the seven reference runs (ADR 0019, decision 5).

``tests/fixtures/legacy_ee`` holds what legacy's Earth Engine module wrote in seven
cities (``MANIFEST.json``), and ``<city>_inputs.gpkg`` what it read. Everything after the
composite is checked here on legacy's own 50 m raster: the grid, the extent, each park's
mean NDVI and which parks are green. The composite itself needs the scenes, so it is
``tests/integration/test_green_space_replica_live.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
import rasterio

from ghsci.imagery import legacy_ee
from ghsci.spatial.geo import reproject

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parents[1] / "fixtures" / "legacy_ee"
CITIES = sorted(json.loads((FIXTURES / "MANIFEST.json").read_text())["cities"])
NODATA = -9999


@pytest.fixture(scope="module", params=CITIES)
def city(request: pytest.FixtureRequest, tmp_path_factory: Any) -> dict[str, Any]:
    """A reference run, its region as the loader gets it (EPSG:4326), and its raster
    as the loader's composite."""
    name = request.param
    inputs = FIXTURES / f"{name}_inputs.gpkg"
    region = gpd.read_file(inputs, layer="region").to_crs(4326).geometry.iloc[0]
    composite = tmp_path_factory.mktemp(name) / "ndvi.tif"
    with rasterio.open(FIXTURES / f"{name}_R-A_lpugs_ndvi50.tif") as src:
        reference, profile = src.read(1), src.profile
    with rasterio.open(composite, "w", **profile | {"nodata": np.nan}) as dst:
        dst.write(np.where(reference == NODATA, np.nan, reference), 1)
    return {
        "name": name,
        "region": region,
        "crs": str(profile["crs"]),
        "transform": profile["transform"],
        "reference": reference,
        "composite": composite,
        "parks": gpd.read_file(inputs, layer="parks"),
        "lpugs": gpd.read_file(
            FIXTURES / f"{name}_R-A.gpkg", layer="large_public_urban_green_space"
        ).set_index("aos_id"),
    }


def test_the_grid_and_extent_are_legacys(city: dict[str, Any]) -> None:
    projected = reproject(city["region"], src_crs="EPSG:4326", dst_crs=city["crs"])
    grid = legacy_ee.grid(projected, city["crs"])
    assert grid.transform == city["transform"]
    assert grid.shape == city["reference"].shape
    np.testing.assert_array_equal(
        legacy_ee.inside(projected, grid), city["reference"] != NODATA
    )


def test_the_green_parks_and_their_means_are_legacys(city: dict[str, Any]) -> None:
    parks = city["parks"]
    stats = legacy_ee.centre_means(
        city["composite"], list(parks.to_crs(4326).geometry), 0.2
    )
    means = dict(zip(parks.aos_id, stats["ndvi"], strict=True))
    green = {aos_id for aos_id, mean in means.items() if mean >= 0.2}
    assert green == set(city["lpugs"].index)
    for aos_id, row in city["lpugs"].iterrows():
        assert means[aos_id] == pytest.approx(row.ndvi_mean, abs=2e-7)


def test_the_green_share_is_legacys(city: dict[str, Any]) -> None:
    stats = legacy_ee.centre_means(city["composite"], [city["region"]], 0.2)
    valid = city["reference"][city["reference"] != NODATA]
    assert stats["green"][0] == pytest.approx(np.mean(valid >= 0.2), abs=1e-12)
    assert stats["valid"][0] == 1.0
