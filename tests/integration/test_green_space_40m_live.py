"""Tier 4 (network-gated) — the default green composite at 40 m, from the real scenes,
on the seven legacy reference cities (design of 2026-11-16, proofs 1, 2, 3 and 5).

40 m is the level legacy read, so the default must land closer to legacy's own parks
than the same recipe at 20 m does: each city's median gap, and the green flags that
differ over the seven cities together. The regions are the fixtures' own, and a run
builds a year of scenes fifteen times: a quarter of an hour at 7 MB/s.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pytest
import rasterio
from rasterio.features import geometry_mask
from rasterio.windows import Window

from ghsci.imagery import legacy_ee, sentinel2
from ghsci.imagery.read import read_window
from ghsci.imagery.stac import item_crs
from ghsci.loaders.builtins.greenness import GreennessLoader
from tests._support import sentinel2 as s2

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="searches Earth Search and reads a year of Sentinel-2 scenes for seven "
        "cities; set GHSCI_NET_TESTS=1 to run",
    ),
]

FIXTURES = Path(__file__).parents[1] / "fixtures" / "legacy_ee"
STAC = "https://earth-search.aws.element84.com/v1"
CITIES = ("lp", "olo", "wlg", "tll", "sdq", "cph", "jib")

Built = Callable[[str, float], tuple[np.ndarray, Path]]


def _region(city: str) -> Any:
    """The fixture's region, EPSG:4326."""
    inputs = FIXTURES / f"{city}_inputs.gpkg"
    return gpd.read_file(inputs, layer="region").to_crs(4326).geometry.iloc[0]


def _in(region: Any, crs: Any) -> Any:
    return gpd.GeoSeries([region], crs=4326).to_crs(crs).iloc[0]


def _parks(city: str) -> gpd.GeoDataFrame:
    """The fixture's parks of at least 1 ha, EPSG:4326."""
    return gpd.read_file(FIXTURES / f"{city}_inputs.gpkg", layer="parks").to_crs(4326)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Built:
    """The default composite of a city at a pixel size, built once: its parks' mean
    NDVI in the order of the ``parks`` layer, and the composite's path."""
    shared = tmp_path_factory.mktemp("cache")
    done: dict[tuple[str, float], tuple[np.ndarray, Path]] = {}

    def build(city: str, res: float) -> tuple[np.ndarray, Path]:
        if (city, res) not in done:
            folder = tmp_path_factory.mktemp(f"{city}_{res:g}")
            features = [
                s2.feature("open_space", f"aos_{row.aos_id}", row.geometry)
                for row in _parks(city).itertuples()
            ]
            region = s2.feature("region", "project_region", _region(city))
            upstreams = {
                "region": s2.upstream("region", [region]),
                "open_space": s2.upstream("open_space", features),
                "raster_grid": s2.upstream("raster_grid", []),
            }
            batch = GreennessLoader().derive(
                s2.context(folder, cache_dir=shared, resolution_m=res), upstreams
            )
            means = {
                o.feature_id: o.value_numeric
                for o in batch.observations
                if o.attribute_key == "ndvi_mean"
            }
            ndvi = np.array(
                [np.nan if means.get(f.id) is None else means[f.id] for f in features],
                np.float64,
            )
            done[city, res] = ndvi, next(folder.rglob("ndvi.tif"))
        return done[city, res]

    return build


def _legacy(city: str, tmp: Path) -> tuple[np.ndarray, np.ndarray]:
    """Legacy's own mean NDVI per park, and whether legacy counts the park green."""
    with rasterio.open(FIXTURES / f"{city}_R-A_lpugs_ndvi50.tif") as src:
        ndvi, profile = src.read(1).astype(np.float32), src.profile
    ndvi[ndvi == -9999] = np.nan
    copy = tmp / f"{city}_legacy.tif"
    profile = {k: v for k, v in profile.items() if not k.startswith("block")}
    with rasterio.open(
        copy, "w", **profile | {"dtype": "float32", "nodata": np.nan}
    ) as dst:
        dst.write(ndvi, 1)
    parks = _parks(city)
    lpugs = gpd.read_file(
        FIXTURES / f"{city}_R-A.gpkg", layer="large_public_urban_green_space"
    )
    means = legacy_ee.centre_means(copy, list(parks.geometry), 0.2)["ndvi"]
    return means, parks.aos_id.isin(set(lpugs.aos_id)).to_numpy()


def _against_legacy(
    city: str, built: Built, tmp: Path
) -> tuple[int, dict[float, float], dict[float, int]]:
    """Over the parks legacy and both builds see: how many there are and, at 20 m and
    at 40 m, the median gap to legacy's mean and the green flags that differ from
    legacy's."""
    legacy, legacy_green = _legacy(city, tmp)
    at = {res: built(city, res)[0] for res in (20.0, 40.0)}
    seen = np.isfinite(legacy) & np.isfinite(at[20.0]) & np.isfinite(at[40.0])
    gap = {res: float(np.median(np.abs(v - legacy)[seen])) for res, v in at.items()}
    flags = {
        res: int(((v >= 0.2) != legacy_green)[seen].sum()) for res, v in at.items()
    }
    return int(seen.sum()), gap, flags


@pytest.mark.parametrize("city", CITIES)
def test_the_default_is_closer_to_legacy_at_40_m_than_at_20_m(
    city: str, built: Built, tmp_path: Path
) -> None:
    parks, gap, flags = _against_legacy(city, built, tmp_path)
    print(f"{city}: {parks} parks, median gap {gap}, flags differing {flags}")
    assert gap[40.0] < gap[20.0]


def test_no_more_green_flags_differ_from_legacy_at_40_m_than_at_20_m(
    built: Built, tmp_path: Path
) -> None:
    """Over the seven cities together, not city by city (the owner's decision of
    2026-11-16): a park whose mean sits on the 0.2 line changes its flag with the pixel
    size, either way. Olomouc's half-lake park (``aos_id`` 821, 120 ha) is 0.1792 in
    legacy, 0.1987 at 20 m and 0.2161 at 40 m, the one flag 40 m adds in a city."""
    differing = {20.0: 0, 40.0: 0}
    for city in CITIES:
        flags = _against_legacy(city, built, tmp_path)[2]
        for res in differing:
            differing[res] += flags[res]
    print(f"all seven: flags differing {differing}")
    assert differing[40.0] <= differing[20.0]


def test_las_palmas_at_40_m_holds_no_surprise_against_10_m(built: Built) -> None:
    fine, coarse = built("lp", 10.0)[0], built("lp", 40.0)[0]
    seen = np.isfinite(fine) & np.isfinite(coarse)
    shift = float((coarse - fine)[seen].mean())
    flips = int(((coarse >= 0.2) != (fine >= 0.2))[seen].sum())
    print(
        f"lp: {seen.sum()} parks, 40 m minus 10 m {shift:+.4f}, flags changed {flips}"
    )
    assert -0.051 <= shift <= -0.021 and flips <= 5


@pytest.mark.parametrize(
    ("city", "zones", "corners"),
    [("olo", 1, 2), ("jib", 1, 4), ("wlg", 2, 2), ("tll", 2, 2)],
)
def test_every_pixel_of_the_region_is_observed(
    city: str, zones: int, corners: int, built: Built
) -> None:
    region = _region(city)
    june = sentinel2.search(
        STAC, "sentinel-2-c1-l2a", region.bounds, "2025-06-01", "2025-07-01", 90.0
    )
    # the region still tests what it is here for
    assert len({item_crs(i) for i in june}) == zones
    assert (
        len({tuple(v % 40 for v in sentinel2._lattice(i, 40.0)[1:3]) for i in june})
        >= corners
    )
    with rasterio.open(built(city, 40.0)[1]) as src:
        count = src.read(2)
        inside = ~geometry_mask([_in(region, src.crs)], count.shape, src.transform)
    assert count[inside].min() > 0


def test_a_live_40_m_block_is_the_mean_of_its_sixteen_pixels() -> None:
    june = sentinel2.search(
        STAC,
        "sentinel-2-c1-l2a",
        _region("lp").bounds,
        "2025-06-01",
        "2025-07-01",
        90.0,
    )
    scene = min(
        june, key=lambda i: i["properties"].get("s2:nodata_pixel_percentage", 100)
    )
    for band in ("red", "nir"):
        href = scene["assets"][band]["href"]
        fine = read_window(href, Window(4096, 4096, 2048, 2048)).astype(np.float64)
        copy = read_window(href, Window(1024, 1024, 512, 512), level=1)
        blocks = fine.reshape(512, 4, 512, 4)
        whole = (blocks > 0).all(axis=(1, 3))  # GDAL leaves nodata out of a mean
        assert whole.mean() > 0.5
        assert np.abs(copy - blocks.mean(axis=(1, 3)))[whole].max() <= 0.5
