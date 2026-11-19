"""Tier 4 (network-gated) — urban heat's imagery at 40 m, from the real scenes, on the
seven legacy reference cities (design of 2026-11-13, proofs 2, 5 and 9).

What the design set before anything was measured, and what was then measured
(2026-11-17, the hot season of 2025; ``METHODOLOGY_DECISIONS.md`` has the table):

- Sentinel-2 at 40 m against the same scenes at 10 m, at 1 km: RMSE at most 0.01 for
  ``ndvi_hot`` and ``ndbi``, and at most 5 % of cells changing class. It did not hold
  everywhere: over every square that touches the region the RMSE reaches 0.043
  (Tallinn), because a 40 m pixel counts only when all four classification pixels under
  it are clear land, so the shoreline drops out; and 6 of Las Palmas's 57 cells change
  class. The owner kept 40 m.
- Landsat on its own pixels against the remote warp it replaced: 0.05 °C and 0.002 of
  albedo. It did not hold (0.08 to 0.24 °C), and not because of the read: the old grid
  sat 15 m off the scenes' pixels, so every scene was resampled by half a pixel. Against
  a warp onto the scenes' own grid the read agrees within 0.01 °C. The owner's goal (the
  fastest replica of legacy's pipeline) needs the scenes' own pixels, so they stay.

So the bounds asserted here are guards, set after measuring at about one and a half
times the largest value seen: on squares that are all land for 40 m against 10 m, on
the scenes' own grid for Landsat. They catch a read that gets worse; they are not the
margins the design set.

After the green index, heat downloads no red, near-infrared or classification block:
that one held as set.

The regions are the fixtures' own. A run builds each city's hot season four times, once
at 10 m and once warped remotely: about half an hour.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import geopandas as gpd
import numpy as np
import pytest

from ghsci.imagery import landsat, planetary, read
from ghsci.imagery.composite import build_composite
from ghsci.imagery.zonal import squares_to_cells
from ghsci.indicators.builtins import urban_heat as heat
from ghsci.indicators.builtins._params import HeatIndexParams
from ghsci.loaders.builtins.greenness import GreennessLoader
from tests._support import sentinel2 as s2
from tests.perf import heat_probe as probe
from tests.perf.composite_probe import Recorded

pytestmark = [
    pytest.mark.network,
    pytest.mark.skipif(
        not os.environ.get("GHSCI_NET_TESTS"),
        reason="reads CHELSA and a hot season of Landsat and Sentinel-2 scenes for "
        "seven cities, at 40 m and at 10 m; set GHSCI_NET_TESTS=1 to run",
    ),
]

FIXTURES = Path(__file__).parents[1] / "fixtures" / "legacy_ee"
CITIES = ("lp", "olo", "wlg", "tll", "sdq", "cph", "jib")
YEAR = 2025
SENTINEL2_ASSETS = {"B04", "B08", "B11", "SCL"}
#: Legacy's own value of each input the imagery does not make, by its layer.
OTHER_INPUTS = {
    "lcz_rank": ("guhvi_lcz", "remapped"),
    "pop_density": ("guhvi_popd", "ghs_pop"),
    "popv_pct": ("guhvi_popv", "percent_popv"),
    "cdr": ("guhvi_cdr", "child_dependency_ratio"),
    "shdi": ("guhvi_shdi", "b1"),
    "imr": ("guhvi_imr", "b1"),
}
CTX = SimpleNamespace(methodology=SimpleNamespace(grid_cell_min_inside=0.1))

#: Guards, not the design's margins (see the module docstring). Measured largest values:
#: 0.0134 (Copenhagen's NDBI on all-land squares), 6 of 57 cells (Las Palmas),
#: 0.0099 °C and 0.0001 of albedo (Olomouc, whose scenes are in two UTM zones).
INDEX_RMSE_ON_LAND = 0.02
CELLS_CHANGING_CLASS = 0.15
LANDSAT_LST_RMSE_C = 0.02
LANDSAT_ALBEDO_RMSE = 0.0005


def _region(city: str) -> Any:
    inputs = FIXTURES / f"{city}_inputs.gpkg"
    return gpd.read_file(inputs, layer="region").to_crs(4326).geometry.union_all()


def _warped_landsat(items: list[dict[str, Any]], region: Any, out: Path) -> None:
    """Landsat read the way the loader read it before it took the scenes' own pixels,
    every file warped remotely (nearest) and never kept, but onto the scenes' own grid:
    the same pixels by another read."""
    grid = landsat.covering_grid(items, region.bounds)

    def scene(item: dict[str, Any]) -> Any:
        def band(asset: str) -> Any:
            return read.read_onto(planetary.signed(item["assets"][asset]["href"]), grid)

        clear = (band("qa_pixel") & landsat._NOT_CLEAR) == 0
        if not clear.any():
            return None
        clear &= band("qa_radsat") == 0
        thermal = band("lwir11").astype(np.float64)
        clear &= thermal > 0
        lst = thermal * landsat._ST_SCALE + landsat._ST_OFFSET - landsat._KELVIN
        weighted = sum(
            weight
            * (band(asset).astype(np.float64) * landsat._SR_SCALE + landsat._SR_OFFSET)
            for asset, weight in landsat._ALBEDO_WEIGHTS.items()
        )
        albedo = (weighted + landsat._ALBEDO_CONSTANT) / landsat._ALBEDO_DIVISOR
        return [(lst, clear), (albedo, clear)]

    build_composite(items, grid, scene, out, layers=2)


Built = Callable[[str], dict[str, Any]]


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Built:
    """Per city, once: its squares with Sentinel-2 at 40 m, at 10 m, and with Landsat
    warped."""
    cities: dict[str, dict[str, Any]] = {}

    def build(city: str) -> dict[str, Any]:
        if city not in cities:
            folder, region = tmp_path_factory.mktemp(city), _region(city)
            found = probe.scenes(region, YEAR)
            context = s2.context(folder / "run", cache_dir=folder / "cache")
            with read.block_store(context) as blocks:
                probe.landsat_composite(
                    found["landsat"], region.bounds, folder / "landsat.tif", blocks
                )
                for res in (40.0, 10.0):
                    probe.sentinel2_composite(
                        found["sentinel2"],
                        region.bounds,
                        res,
                        folder / f"sentinel2_{res:g}.tif",
                        blocks,
                    )
            _warped_landsat(found["landsat"], region, folder / "warped.tif")
            at_40, own = folder / "sentinel2_40.tif", folder / "landsat.tif"
            cities[city] = {
                "region": region,
                "at_40": probe.squares(region, at_40, own),
                "at_10": probe.squares(region, folder / "sentinel2_10.tif", own),
                "warped": probe.squares(region, at_40, folder / "warped.tif"),
            }
        return cities[city]

    return build


def _rmse(
    a: dict[str, Any], b: dict[str, Any], key: str, where: Any = True
) -> tuple[float, int]:
    """Over the squares ``where`` that touch the region and have a value both ways;
    and how many they are."""
    both = a["in_region"] & where & np.isfinite(a[key]) & np.isfinite(b[key])
    assert both.sum() >= 10, f"{key}: only {both.sum()} squares to compare"
    error = np.sqrt(np.mean((a[key][both] - b[key][both]) ** 2))
    return float(error), int(both.sum())


@pytest.mark.parametrize("city", CITIES)
def test_on_land_40_m_stays_close_to_10_m(city: str, built: Built) -> None:
    at_40, at_10 = built(city)["at_40"], built(city)["at_10"]
    all_land = (at_40["heat_land_share"] >= 0.999) & (at_10["heat_land_share"] >= 0.999)
    for key in probe.PAIRS_KEYS:
        everywhere, squares = _rmse(at_40, at_10, key)
        on_land, land_squares = _rmse(at_40, at_10, key, all_land)
        print(
            f"\n{city} {key}: 40 m against 10 m, RMSE at 1 km {everywhere:.4f} over "
            f"{squares} squares, {on_land:.4f} over the {land_squares} all land"
        )
        assert on_land <= INDEX_RMSE_ON_LAND


@pytest.mark.parametrize("city", CITIES)
def test_landsat_on_its_own_pixels_is_the_warp_onto_them(
    city: str, built: Built
) -> None:
    found = built(city)
    lst, _ = _rmse(found["at_40"], found["warped"], "lst_c")
    albedo, _ = _rmse(found["at_40"], found["warped"], "albedo")
    print(f"\n{city}: own pixels against the warp: {lst:.4f} °C, {albedo:.5f} albedo")
    assert lst <= LANDSAT_LST_RMSE_C
    assert albedo <= LANDSAT_ALBEDO_RMSE


def _classes(city: str, values: dict[str, Any], region: Any) -> dict[Any, float]:
    """The heat class of each of legacy's 1 km cells of the city: the imagery inputs
    from ``values`` as the loader hands them to a cell, every other input legacy's
    own, through the indicators' kernels in their order."""
    reference = FIXTURES / f"{city}_R-A.gpkg"
    cells = gpd.read_file(reference, layer="guhvi_lst").to_crs(4326)
    ids = [geometry.wkb for geometry in cells.geometry]
    on_cells = squares_to_cells(
        np.stack([values[key] for key in probe.SQUARE_KEYS]),
        probe.lattice_of(region),
        list(cells.geometry),
    )
    inputs: dict[str, dict[Any, float]] = {
        key: {
            cell: float(value)
            for cell, value in zip(ids, on_cells[:, column], strict=True)
            if np.isfinite(value)
        }
        for column, key in enumerate(probe.SQUARE_KEYS)
    }
    for key, (layer, column) in OTHER_INPUTS.items():
        frame = gpd.read_file(reference, layer=layer).to_crs(4326)
        inputs[key] = {
            geometry.wkb: float(value)
            for geometry, value in zip(frame.geometry, frame[column], strict=True)
            if np.isfinite(value)
        }
    inputs["inside"] = dict(
        zip(ids, cells["overlap_percentage"].to_numpy(float) / 100, strict=True)
    )
    params = HeatIndexParams()
    parts = {
        "exposure": heat.urban_heat_exposure_index(CTX, inputs, params),
        "sensitivity": heat.urban_heat_sensitivity_index(CTX, inputs, params),
        "adaptive_capability": heat.urban_heat_adaptive_capability_index(
            CTX, inputs, None
        ),
    }
    index = heat.urban_heat_guhvi(
        CTX,
        {
            pillar: dict(zip(batch.feature_ids, batch.values, strict=True))
            for pillar, batch in parts.items()
        },
        None,
    )
    classes = heat.urban_heat_guhvi_class(
        CTX,
        {
            "index": dict(zip(index.feature_ids, index.values, strict=True)),
            "inside": inputs["inside"],
        },
        None,
    )
    return dict(zip(classes.feature_ids, classes.values, strict=True))


@pytest.mark.parametrize("city", CITIES)
def test_few_cells_change_class_between_40_m_and_10_m(city: str, built: Built) -> None:
    found = built(city)
    at_40 = _classes(city, found["at_40"], found["region"])
    at_10 = _classes(city, found["at_10"], found["region"])
    both = sorted(set(at_40) & set(at_10))
    assert len(both) >= 20, f"only {len(both)} cells with a class both ways"
    changed = sum(at_40[cell] != at_10[cell] for cell in both)
    print(f"\n{city}: {changed} of {len(both)} cells change class")
    assert changed / len(both) <= CELLS_CHANGING_CLASS


def _green(region: Any, folder: Path, keys: set[str]) -> None:
    """The green index's year, its downloads added to ``keys``."""
    real = read.block_store

    @contextmanager
    def recording(ctx: Any) -> Any:
        with real(ctx) as kept:
            yield Recorded(kept, keys)

    upstreams = {
        "region": s2.upstream(
            "region", [s2.feature("region", "project_region", region)]
        ),
        "open_space": s2.upstream("open_space", []),
        "raster_grid": s2.upstream("raster_grid", []),
    }
    context = s2.context(folder / "green", cache_dir=folder / "cache", year=YEAR)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(read, "block_store", recording)
        GreennessLoader().derive(context, upstreams)


def _heat(region: Any, folder: Path, keys: set[str]) -> None:
    """Heat's hot season on the same store, its downloads added to ``keys``."""
    found = probe.scenes(region, YEAR)
    context = s2.context(folder / "heat", cache_dir=folder / "cache")
    (folder / "heat").mkdir(parents=True, exist_ok=True)
    with read.block_store(context) as kept:
        blocks = Recorded(kept, keys)
        probe.landsat_composite(
            found["landsat"], region.bounds, folder / "heat" / "landsat.tif", blocks
        )
        probe.sentinel2_composite(
            found["sentinel2"],
            region.bounds,
            40.0,
            folder / "heat" / "sentinel2.tif",
            blocks,
        )


def test_after_green_heat_downloads_only_short_wave_infrared(tmp_path: Path) -> None:
    region, green, season = _region("lp"), set[str](), set[str]()
    _green(region, tmp_path, green)
    _heat(region, tmp_path, season)
    downloaded = probe.by_asset(season)
    print(f"\nlp: after green, heat downloads {downloaded}")
    assert set(downloaded) & SENTINEL2_ASSETS == {"B11"}


def test_after_heat_green_downloads_none_of_the_seasons_blocks(tmp_path: Path) -> None:
    region = _region("lp")
    alone, season, after = set[str](), set[str](), set[str]()
    _green(region, tmp_path / "a", alone)
    _heat(region, tmp_path / "b", season)
    _green(region, tmp_path / "b", after)
    shared = season & alone
    print(f"\nlp: green alone {len(alone)} blocks, after heat {len(after)}")
    assert shared  # the season's red, near-infrared and classification blocks
    assert after == alone - season
