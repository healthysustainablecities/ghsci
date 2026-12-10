"""Tier 4 (network-gated) — the legacy heat method's season and other inputs, against
the parity study's own replica (design of 2026-11-13, section 3; proof 3's second step).

``ghsci.imagery.modis`` and ``ghsci.imagery.legacy_heat_inputs`` are ports of the
study's ``open_guhvi.py`` and ``lf_guhvi_x.py``, whose runs on the seven reference
cities are kept outside the repository. Set ``GHSCI_PARITY_DIR`` to the folder that
holds its ``open-arm/`` and ``open-inputs/``.

What must hold by construction: the climate zone rank, the two deprivation components
and the land share are the study's to the last digit, since both sides read the same
bytes by the same rule (the zone map from Zenodo, GRDI and the water polygons from the
study's own copies). The season is the study's while Planetary Computer lists the same
MODIS days.

Population is not such an input. It comes from the project's own population layer
(``_heat_population``), where legacy read GHS-POP at 1 km and WorldPop 2020: its
distance from the study is printed, never asserted. Part 3 judges it under the study's
protocol.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

from ghsci.imagery import legacy_heat_inputs as inputs
from ghsci.imagery import modis
from ghsci.imagery.ee_emulation import Points, pyramid_factor, simplified
from tests.integration import _legacy_heat_live as live

pytestmark = live.gates("the climate zone map and five years of MODIS for seven cities")

FIXTURES, CITIES = live.FIXTURES, live.CITIES
#: The study's arms that read GRDI itself; the others borrowed legacy's cells.
READ_GRDI = ("LFXU", "LFU")
#: The study's frozen arms read the zone map three levels up on both grids.
FROZEN_ZONE_FACTOR = 8
SAME = 1e-6

Setup = Callable[[str], dict[str, Any]]


_root = live.root


def _study(city: str, arms: tuple[str, ...]) -> tuple[pd.DataFrame, dict[str, Any]]:
    """The first of ``arms`` the study ran for the city: its cells and its log."""
    found = live.study(city, arms)
    assert found is not None, f"the study has none of {arms} for {city}"
    return found


def _on(values: np.ndarray, cells: Points, frame: pd.DataFrame) -> np.ndarray:
    """``values`` (on ``cells``) at the study's cells, by their centres."""
    return np.asarray(values[live.at(cells, frame)], np.float64)


def _same(ours: np.ndarray, theirs: np.ndarray, what: str) -> None:
    np.testing.assert_array_equal(np.isfinite(ours), np.isfinite(theirs), what)
    both = np.isfinite(ours)
    largest = float(np.abs(ours[both] - theirs[both]).max()) if both.any() else 0.0
    print(f"\n{what}: {int(both.sum())} cells, largest difference {largest:.2e}")
    assert largest <= SAME, what


@pytest.fixture(scope="module")
def setup() -> Setup:
    """Per city, once: the region, legacy's two grids and legacy's season."""
    cities: dict[str, dict[str, Any]] = {}

    def build(city: str) -> dict[str, Any]:
        if city not in cities:
            cities[city] = live.city_setup(city)
        return cities[city]

    return build


@pytest.mark.parametrize("city", CITIES)
def test_the_zone_rank_is_the_studys(city: str, setup: Setup) -> None:
    """On the cells, against the study's arm on the measured level rule; where the
    study ran only its frozen arm, the comparison holds if the rule picks the frozen
    level here, and says so otherwise."""
    found = setup(city)
    grids = found["grids"]
    factors = {
        name: pyramid_factor(inputs.LCZ_PIXEL, 10**9, "EPSG:4326", points)
        for name, points in grids.items()
    }
    cells, log = _study(city, ("LFXU", "LFX", "LFU"))
    theirs = log.get("lcz_levels") or dict.fromkeys(
        ("cells", "lat"), FROZEN_ZONE_FACTOR
    )
    print(
        f"\n{city} zone map levels: ours {factors}, the study's {theirs} ({log['arm']})"
    )
    if theirs["cells"] != factors["cells"]:
        pytest.skip(f"the study's {log['arm']} arm read another level on the cells")
    rank = inputs.zone_rank({"cells": grids["cells"]}, found["lon"])["cells"][0]
    _same(_on(rank, grids["cells"], cells), cells["lcz_raw"].to_numpy(float), city)


@pytest.mark.parametrize("city", ["lp", "olo", "wlg"])
def test_the_zone_rank_on_the_lattice_is_the_studys(city: str, setup: Setup) -> None:
    """The lattice sets the rank's range. The study kept its lattice for three cities,
    from a frozen arm."""
    found = setup(city)
    lattice = found["grids"]["lattice"]
    factor = pyramid_factor(inputs.LCZ_PIXEL, 10**9, "EPSG:4326", lattice)
    if factor != FROZEN_ZONE_FACTOR:
        pytest.skip(f"the rule reads level {factor} here, the frozen arm read 8")
    kept = np.load(_root() / "open-arm" / city / "LFU" / "layers_lat.npz")
    np.testing.assert_allclose(lattice.x, kept["LX"], atol=1e-9)
    rank, mask = inputs.zone_rank({"lattice": lattice}, found["lon"])["lattice"]
    np.testing.assert_array_equal(mask > 0, kept["lcz_m"] > 0)
    both = mask > 0
    assert float(np.abs(rank[both] - kept["lcz_v"][both]).max()) <= SAME


@pytest.mark.parametrize("city", CITIES)
def test_the_deprivation_components_are_the_studys(city: str, setup: Setup) -> None:
    grids = setup(city)["grids"]
    cells, _ = _study(city, READ_GRDI)
    folder = _root() / "open-inputs" / "grdi"
    files = {
        "shdi": folder / "povmap-grdi-v1_SHDI.tif",
        "imr": folder / "povmap-grdi-v1_IMR.tif",
    }
    found = inputs.deprivation(files, {"cells": grids["cells"]})
    for key in files:
        ours = _on(found[key]["cells"][0], grids["cells"], cells)
        _same(ours, cells[f"{key}_raw"].to_numpy(float), f"{city} {key}")


@pytest.mark.parametrize("city", CITIES)
def test_the_land_share_is_the_studys(city: str, setup: Setup) -> None:
    found = setup(city)
    cells = pd.read_csv(_root() / "open-arm" / city / "OL" / "cells.csv")
    water = (
        f"/vsizip/{_root()}/open-inputs/osmwater/water-polygons-split-4326.zip/"
        "water-polygons-split-4326/water_polygons.shp"
    )
    land = inputs.land_share(
        water, found["grids"]["cells"], found["region"], simplified(found["region"])
    )
    ours = _on(land, found["grids"]["cells"], cells)
    _same(ours, cells["land"].to_numpy(float), f"{city} land share")


@pytest.mark.parametrize("city", CITIES)
def test_the_season_is_legacys(city: str, setup: Setup) -> None:
    """Legacy's own season for 2025, from the fixture. A difference is reported with
    the monthly means beside the study's, since the catalogue can have changed."""
    found = setup(city)
    items = modis.search(found["bbox"], 2025)
    monthly = modis.monthly_day_max(
        items, found["region"], simplified(found["region"]), found["crs"]
    )
    log = json.loads(
        (_root() / "open-arm" / city / "OL" / "guhvi_log.json").read_text()
    )
    theirs = [log["monthly"][str(month)] for month in range(1, 13)]
    print(
        f"\n{city}: {len(items)} MODIS days (the study {log.get('modis_items')}), "
        f"season {modis.season(monthly, 2025)}"
        f"\n  ours   {[round(v, 2) for v in monthly]}"
        f"\n  theirs {[round(v, 2) for v in theirs]}"
    )
    assert modis.season(monthly, 2025) == found["season"]


# --- population: measured against the study, never asserted ---------------------------

#: The population layers measured: the shipped example's product, and the other preset.
LAYERS = ("ghsl_ghs_pop_r2023a", "worldpop_r2025a")
AGE_YEAR = live.AGE_YEAR


def _distance(ours: np.ndarray, theirs: np.ndarray) -> dict[str, float]:
    """How far two columns of the same cells are: the RMSE, the rank correlation, and
    the RMSE of their scores, each side scaled 0 to 100 by its own range over these
    cells (the index reads scores, though it takes the range on the lattice)."""
    both = np.isfinite(ours) & np.isfinite(theirs)
    a, b = ours[both], theirs[both]

    def score(v: np.ndarray) -> np.ndarray:
        return np.asarray((v - v.min()) / (v.max() - v.min()) * 100)

    return {
        "cells": int(both.sum()),
        "only_ours": int((np.isfinite(ours) & ~both).sum()),
        "only_theirs": int((np.isfinite(theirs) & ~both).sum()),
        "rmse": float(np.sqrt(((a - b) ** 2).mean())),
        "rank_correlation": float(pd.Series(a).corr(pd.Series(b), method="spearman")),
        "score_rmse": float(np.sqrt(((score(a) - score(b)) ** 2).mean())),
        "mean_ours": float(a.mean()),
        "mean_theirs": float(b.mean()),
    }


_project_cells = live.project_cells


def _buffer_in_degrees(found: dict[str, Any]) -> Any:
    return found["buffer_deg"]


@pytest.mark.parametrize("preset", LAYERS)
@pytest.mark.parametrize("city", CITIES)
def test_population_density_from_the_projects_layer_is_reported(
    city: str, preset: str, setup: Setup, tmp_path: Path
) -> None:
    """Legacy took GHS-POP 2025's 1 km pixel under each cell's centre. Here the density
    is the project's own population over the same square, from either preset."""
    from ghsci.loaders.builtins import _heat_population

    found = setup(city)
    cells, _ = _study(city, ("LFXU", "LFX", "LFU"))
    west, south, east, north = _buffer_in_degrees(found).buffer(0.02).bounds
    geometries, people = _project_cells(tmp_path, preset, (west, south, east, north))
    grid = found["grids"]["cells"]
    density = _heat_population.density_on(
        people, geometries, {"cells": grid}, found["crs"]
    )["cells"][0]
    gap = _distance(_on(density, grid, cells), cells["popd_raw"].to_numpy(float))
    print(f"\nGAP density {city} {preset} {json.dumps(gap)}")
    assert gap["cells"] > 0


@pytest.mark.parametrize("city", CITIES)
def test_the_age_figures_from_the_default_methods_files_are_reported(
    city: str, setup: Setup, tmp_path: Path
) -> None:
    """Legacy read WorldPop 2020 at 100 m through Earth Engine's pyramid. Here the two
    figures are the default method's, from the year's 1 km files, on legacy's cells."""
    from ghsci.loaders.builtins import _age_structure, _heat_population
    from ghsci.loaders.builtins._population_countries import countries_reaching

    found = setup(city)
    cells, _ = _study(city, ("LFXU", "LFX", "LFU"))
    reach = _buffer_in_degrees(found)
    files = [
        _age_structure.national_files(
            iso3,
            AGE_YEAR,
            base=tmp_path / "cache" / _age_structure.NAMESPACE,
            cache_catalog_path=None,
            cache_enabled=False,
            force=False,
        )
        for iso3 in countries_reaching(reach)
    ]
    bands, profile = _age_structure.age_groups(
        [f for f in files if f is not None], reach.bounds
    )
    grid = found["grids"]["cells"]
    vulnerable, dependency = _heat_population.age_on(bands, profile, {"cells": grid})
    for name, column, layer in (
        ("vulnerable", "popv_raw", vulnerable),
        ("dependency", "cdr_raw", dependency),
    ):
        ours = _on(layer["cells"][0], grid, cells)
        gap = _distance(ours, cells[column].to_numpy(float))
        print(f"\nGAP {name} {city} r2025a_1km {json.dumps(gap)}")
        assert gap["cells"] > 0


# --- why population differs: legacy's own files, read plainly ---------------------------

ISO3 = {
    "lp": "ESP",
    "olo": "CZE",
    "wlg": "NZL",
    "tll": "EST",
    "sdq": "DOM",
    "cph": "DNK",
    "jib": "DJI",
}
LEGACY_AGES = (0, 1, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80)


@pytest.mark.parametrize("city", CITIES)
def test_how_legacy_sampled_its_density_is_reported(city: str, setup: Setup) -> None:
    """On legacy's own file (GHS-POP 2025, 1 km): the pixel under a cell's centre, which
    is legacy's figure, against the area-weighted mean of the same file over the cell's
    square. What is left is the sampling, since the product is the same."""
    import rasterio
    from rasterio.windows import from_bounds

    from ghsci.imagery.zonal import band_means

    name = "GHS_POP_E2025_GLOBE_R2023A_54009_1000_V1_0"
    path = f"/vsizip/{_root()}/open-inputs/ghspop/{name}.zip/{name}.tif"
    found = setup(city)
    grid = found["grids"]["cells"]
    cells, _ = _study(city, ("LFXU", "LFX", "LFU"))
    squares = list(grid.squares().ravel())
    with rasterio.open(path) as src:
        west, south, east, north = (
            gpd.GeoSeries(squares, crs=found["crs"]).to_crs(src.crs).total_bounds
        )
        window = (
            from_bounds(
                west - 2000, south - 2000, east + 2000, north + 2000, src.transform
            )
            .round_offsets()
            .round_lengths()
        )
        people = src.read(1, window=window).astype(np.float32)
        profile = {
            "driver": "GTiff",
            "width": people.shape[1],
            "height": people.shape[0],
            "count": 1,
            "dtype": "float32",
            "crs": src.crs,
            "transform": src.window_transform(window),
        }
    people[people < 0] = np.nan
    mean = band_means(people[np.newaxis], profile, squares, geometry_crs=found["crs"])
    gap = _distance(
        _on(mean[:, 0].reshape(grid.x.shape), grid, cells),
        cells["popd_raw"].to_numpy(float),
    )
    print(f"\nSAMPLING density {city} {json.dumps(gap)}")
    assert gap["cells"] > 0


@pytest.mark.parametrize("city", CITIES)
def test_legacys_age_files_read_plainly_are_reported(city: str, setup: Setup) -> None:
    """From legacy's own files (WorldPop 2020, 100 m), summed over the region's bounding
    box with no pyramid and no mask: the vulnerable share and the child dependency
    ratio, beside the mean of legacy's per-cell figures."""
    import rasterio
    from rasterio.windows import from_bounds

    iso3 = ISO3[city]
    folder = _root() / "open-inputs" / "worldpop2020" / iso3
    people = dict.fromkeys(LEGACY_AGES, 0.0)
    for age in LEGACY_AGES:
        for sex in "fm":
            name = f"{iso3.lower()}_{sex}_{age}_2020_constrained.tif"
            with rasterio.open(folder / name) as src:
                window = (
                    from_bounds(*setup(city)["bbox"], src.transform)
                    .round_offsets()
                    .round_lengths()
                )
                pixels = src.read(1, window=window).astype(float)
                people[age] += float(
                    pixels[(pixels != src.nodata) & (pixels >= 0)].sum()
                )
    everybody = sum(people.values())
    cells, _ = _study(city, ("LFXU", "LFX", "LFU"))
    report = {
        "vulnerable_plain": sum(people[a] for a in (0, 1, 65, 70, 75, 80))
        / everybody
        * 100,
        "vulnerable_legacy_cells_mean": float(np.nanmean(cells["popv_raw"])),
        "dependency_plain": sum(people[a] for a in LEGACY_AGES[:4])
        / sum(people[a] for a in LEGACY_AGES[4:14])
        * 100,
        "dependency_legacy_cells_mean": float(np.nanmean(cells["cdr_raw"])),
    }
    print(f"\nPLAIN age {city} {json.dumps(report)}")
    assert everybody > 0
