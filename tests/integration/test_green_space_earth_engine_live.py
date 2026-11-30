"""Tier 4 (network-gated) — Earth Engine gives legacy's green raster and parks in legacy's
seven reference cities (the fixtures are legacy's own run on Earth Engine)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import ee
import geopandas as gpd
import numpy as np
import pytest
import rasterio

from ghsci.imagery import earth_engine_client, green_ee
from ghsci.loaders.builtins.greenness import GreennessLoader
from tests._support import sentinel2 as s2

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_EARTH_ENGINE__PROJECT"),
        reason="asks Earth Engine; set GHSCI_EARTH_ENGINE__PROJECT and "
        "GHSCI_EARTH_ENGINE__SERVICE_ACCOUNT_KEY_FILE",
    ),
]

FIXTURES = Path(__file__).parents[1] / "fixtures" / "legacy_ee"
NO_DATA = -9999


def _lpugs(city: str) -> gpd.GeoDataFrame:
    return gpd.read_file(
        FIXTURES / f"{city}_R-A.gpkg", layer="large_public_urban_green_space"
    )


def _run(city: str, tmp_path: Path, method: str) -> tuple[set[int], Path]:
    """The loader's green parks (``aos_id``) and its ``ndvi.tif``."""
    manifest = json.loads((FIXTURES / "MANIFEST.json").read_text())["cities"][city]
    inputs = FIXTURES / f"{city}_inputs.gpkg"
    region = gpd.read_file(inputs, layer="region").to_crs(4326).geometry.iloc[0]
    parks = gpd.read_file(inputs, layer="parks").to_crs(4326)
    features = [
        s2.feature("open_space", f"aos_{row.aos_id}", row.geometry)
        for row in parks.itertuples()
    ]
    spaces = dict(zip((f.id for f in features), parks.aos_id, strict=True))
    upstreams = {
        "region": s2.upstream(
            "region", [s2.feature("region", "project_region", region)]
        ),
        "open_space": s2.upstream("open_space", features),
        "raster_grid": s2.upstream("raster_grid", []),
    }
    context = s2.context(
        tmp_path, method=method, metric_crs=f"EPSG:{manifest['srid']}", year=2025
    )
    batch = GreennessLoader().derive(context, upstreams)
    green = {
        int(spaces[o.feature_id])
        for o in batch.observations
        if o.attribute_key == "ndvi_green" and o.value_numeric == 1.0
    }
    return green, next(tmp_path.rglob("ndvi.tif"))


def _bands(tif: Path) -> tuple[np.ndarray, np.ndarray]:
    with rasterio.open(tif) as src:
        return src.read(1), src.read(2)


@pytest.mark.parametrize("city", ["lp", "olo", "wlg", "tll", "sdq", "cph", "jib"])
def test_earth_engine_gives_legacys_raster_and_parks(city: str, tmp_path: Path) -> None:
    green, tif = _run(city, tmp_path, "legacy_ee")
    with rasterio.open(FIXTURES / f"{city}_R-A_lpugs_ndvi50.tif") as src:
        ref = src.read(1)
    ours, count = _bands(tif)
    seen = (ref != NO_DATA) & np.isfinite(ours)
    share = float(np.mean(np.abs(ours - ref)[seen] < 1e-6))
    covered = seen.sum() / (ref != NO_DATA).sum()
    expected = set(map(int, _lpugs(city).aos_id))
    print(  # noqa: T201
        f"{city}: covered={covered:.6f} within1e-6={share:.6f} "
        f"parks_differing={sorted(green ^ expected)}"
    )
    assert green == expected
    assert covered > 0.999
    assert share > 0.999
    # the clear-observation count is never the -9999 no-data value
    assert count.min() >= 0
    assert (count[np.isfinite(ours)] > 0).all()


def test_the_better_mask_runs_and_differs(tmp_path: Path) -> None:
    a = _bands(_run("lp", tmp_path / "a", "legacy_ee")[1])[0]
    b = _bands(_run("lp", tmp_path / "b", "legacy_ee_scl")[1])[0]
    assert np.nanmax(np.abs(a - b)) > 0.01


def test_the_two_masks_build_different_expressions() -> None:
    earth_engine_client.connect()  # an expression cannot be built before it
    image = ee.Image(
        "COPERNICUS/S2_SR_HARMONIZED/20250101T000000_20250101T000000_T28RCS"
    )
    qa60 = green_ee._clear(image, "qa60").serialize()
    scl = green_ee._clear(image, "scl").serialize()
    assert "QA60" in qa60 and "SCL" not in qa60
    assert "SCL" in scl and "QA60" not in scl
