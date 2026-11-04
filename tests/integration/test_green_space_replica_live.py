"""Tier 4 (network-gated) — the ``legacy_ee`` composite from the real scenes reaches
legacy's green parks in two of the seven reference cities (ADR 0019, decision 5).

Olomouc is green with a mild cloud record and Djibouti is arid with a handful of parks
near the 0.2 threshold. A run reads about 300 scenes per city: 39 minutes for both.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import geopandas as gpd
import numpy as np
import pytest
import rasterio

from ghsci.loaders.builtins.greenness import GreennessLoader
from tests._support import sentinel2 as s2

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="searches Earth Search and reads a year of Sentinel-2 scenes and their "
        "cloud masks; set GHSCI_NET_TESTS=1 to run",
    ),
]

FIXTURES = Path(__file__).parents[1] / "fixtures" / "legacy_ee"
#: The parity study's pixels were within 0.0006 of the reference in these cities.
MAX_PIXEL_RMSE = 0.002


@pytest.mark.parametrize("city", ["olo", "jib"])
def test_the_replica_finds_legacys_green_parks(city: str, tmp_path: Path) -> None:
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
        tmp_path, method="legacy_ee", metric_crs=f"EPSG:{manifest['srid']}"
    )

    batch = GreennessLoader().derive(context, upstreams)

    green = {
        spaces[o.feature_id]
        for o in batch.observations
        if o.attribute_key == "ndvi_green" and o.value_numeric == 1.0
    }
    lpugs = gpd.read_file(
        FIXTURES / f"{city}_R-A.gpkg", layer="large_public_urban_green_space"
    )
    assert green == set(lpugs.aos_id)

    with rasterio.open(FIXTURES / f"{city}_R-A_lpugs_ndvi50.tif") as src:
        reference = src.read(1)
    with rasterio.open(next(tmp_path.rglob("ndvi.tif"))) as src:
        replica = src.read(1)
    seen = (reference != -9999) & np.isfinite(replica)
    assert seen.sum() / (reference != -9999).sum() > 0.999
    assert np.sqrt(np.mean((replica - reference)[seen] ** 2)) < MAX_PIXEL_RMSE
