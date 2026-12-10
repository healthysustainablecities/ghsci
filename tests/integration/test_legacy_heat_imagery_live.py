"""Tier 4 (network-gated) — the heat replica's satellite inputs from the real scenes,
against the parity study's own replica and against legacy (design of 2026-11-13,
section 3; the first step of proof 3).

``ghsci.imagery.legacy_heat`` is a port of the study's ``lf_guhvi_x.py``, whose runs on
the seven reference cities are kept outside the repository. Set ``GHSCI_PARITY_DIR`` to
the folder that holds its ``open-arm/<city>/<arm>/cells.csv``. Per city the region is the
fixture's, the buffer its 1,600 m buffer in legacy's project CRS, and the season the
one legacy's run used (the fixture's ``hottest_start_date`` and ``hottest_end_date``).

What must hold by construction, where the catalogue still lists the scenes the study
read: temperature and albedo are the study's to the last digit, since both read the same
Landsat pixels by the same rules. NDVI and NDBI are read here from the 40 m average
each Sentinel-2 file keeps, where the study read 10 m, so they may differ by what that
costs. The two bounds asserted are guards set after the first measurement (2026-11-18,
``METHODOLOGY_DECISIONS.md``), at about one and a half times the largest value seen
(RMSE 0.0014 and one cell at 0.0162, both Copenhagen's NDBI, the cell nine tenths
water), so that a read that gets worse is seen. They were not set before measuring.

The comparison with legacy itself is printed, not asserted: part 3 judges it under the
study's protocol.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import geopandas as gpd
import numpy as np
import pytest

from tests.integration import _legacy_heat_live as live

pytestmark = live.gates(
    "a hot season of Landsat and Sentinel-2 scenes for seven cities"
)

FIXTURES, CITIES = live.FIXTURES, live.CITIES
#: The study's arms on the measured level rule, which the port follows; where that rule
#: changes nothing the study did not run it again, and its first arm stands.
MEASURED_RULE = ("LFXU", "LFX")
ANONYMOUS = ("LFX", "LF")
#: This layer's column in the study's ``cells.csv``.
STUDY_COLUMN = {
    "lst": "lst_raw",
    "albedo": "lsa_raw",
    "ndvi": "ndvi_raw",
    "ndbi": "ndbi_raw",
}
#: Legacy's own layer and column in the fixture.
LEGACY = {"lst": ("guhvi_lst", "lst"), "ndvi": ("guhvi_ndvi", "ndvi")}
SAME = 1e-6
#: Guards set after measuring (module docstring): over a city's cells, and on one cell.
INDEX_RMSE_FROM_40_M = 0.002
INDEX_LARGEST_FROM_40_M = 0.025

Built = Callable[[str], dict[str, Any]]


_study = live.study


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Built:
    """Per city, once: the replica's four layers on legacy's cells, and its scenes."""
    cities: dict[str, dict[str, Any]] = {}

    def build(city: str) -> dict[str, Any]:
        if city not in cities:
            found = live.city_setup(city)
            seen = live.satellite(found, tmp_path_factory.mktemp(city))
            start, end = found["season"]
            print(
                f"\n{city}: {start} to {end}, "
                f"{len(seen['details']['landsat_scene_ids'])} Landsat 8 and "
                f"{seen['sentinel2']} Sentinel-2 scenes "
                f"({len(seen['details']['sentinel2_scenes_without_mask'])} without a "
                f"mask), {seen['seconds']:.0f} s"
            )
            cities[city] = {
                "cells": found["grids"]["cells"],
                "grids": found["grids"],
                "layers": seen["layers"],
                "details": seen["details"],
                "sentinel2": seen["sentinel2"],
            }
        return cities[city]

    return build


def _on(found: dict[str, Any], layer: str, x: Any, y: Any) -> np.ndarray:
    """The replica's ``layer`` at the cells whose centres are ``x, y``; NaN where it is
    masked."""
    cells = found["cells"]
    col = np.round((np.asarray(x, float) - cells.x[0, 0]) / cells.res).astype(int)
    row = np.round((cells.y[0, 0] - np.asarray(y, float)) / cells.res).astype(int)
    values, mask = found["layers"][layer]["cells"]
    return np.where(mask[row, col] > 0, values[row, col], np.nan)


def _difference(
    ours: np.ndarray, theirs: np.ndarray
) -> tuple[float, float, float, int]:
    """Bias, RMSE and largest difference where both have a value, and how many."""
    both = np.isfinite(ours) & np.isfinite(theirs)
    diff = ours[both] - theirs[both]
    if not diff.size:
        return np.nan, np.nan, np.nan, 0
    return (
        float(diff.mean()),
        float(np.sqrt((diff**2).mean())),
        float(np.abs(diff).max()),
        int(diff.size),
    )


def _against_the_study(
    city: str, built: Built, layer: str, arms: tuple[str, ...]
) -> tuple[float, float]:
    """The RMSE and the largest difference from the study's ``layer``; skips where the
    study has no such arm or read other scenes."""
    studied = _study(city, arms)
    if studied is None:
        pytest.skip(f"the study ran none of {arms} for {city}")
    cells, log = studied
    found = built(city)
    ours = {
        "landsat": len(found["details"]["landsat_scene_ids"]),
        "s2": found["sentinel2"],
    }
    theirs = {"landsat": log["landsat"], "s2": log["s2"]}
    sensor = "landsat" if layer in ("lst", "albedo") else "s2"
    if log.get("landsat_usgs_added") and sensor == "landsat":
        pytest.skip(f"{city} {log['arm']}: the study added scenes from USGS")
    if ours[sensor] != theirs[sensor]:
        pytest.skip(
            f"{city}: the catalogue lists {ours[sensor]} {sensor} scenes today, the "
            f"study read {theirs[sensor]}"
        )
    bias, rmse, largest, n = _difference(
        _on(found, layer, cells["cx"], cells["cy"]),
        cells[STUDY_COLUMN[layer]].to_numpy(float),
    )
    print(
        f"\n{city} {layer} against the study's {log['arm']}: bias {bias:+.6f}, RMSE "
        f"{rmse:.6f}, largest {largest:.6f} on {n} of {len(cells)} cells"
    )
    # the same cells have a value: a mask that drifted either way is seen
    np.testing.assert_array_equal(
        np.isfinite(_on(found, layer, cells["cx"], cells["cy"])),
        np.isfinite(cells[STUDY_COLUMN[layer]].to_numpy(float)),
    )
    if sensor == "s2":
        without = len(found["details"]["sentinel2_scenes_without_mask"])
        assert without == log["s2"] - log["s2_with_mask"]
    return rmse, largest


@pytest.mark.parametrize("city", CITIES)
def test_temperature_is_the_studys(city: str, built: Built) -> None:
    _, largest = _against_the_study(city, built, "lst", (*MEASURED_RULE, "LF"))
    assert largest <= SAME


@pytest.mark.parametrize("city", CITIES)
def test_albedo_is_the_studys_stand_in(city: str, built: Built) -> None:
    """Only the study's no-account arms hold albedo on surface reflectance."""
    _, largest = _against_the_study(city, built, "albedo", ANONYMOUS)
    assert largest <= SAME


@pytest.mark.parametrize("city", CITIES)
@pytest.mark.parametrize("index", ["ndvi", "ndbi"])
def test_the_40_m_level_gives_the_studys_indices(
    city: str, index: str, built: Built
) -> None:
    rmse, largest = _against_the_study(city, built, index, (*MEASURED_RULE, "LF"))
    assert rmse <= INDEX_RMSE_FROM_40_M
    assert largest <= INDEX_LARGEST_FROM_40_M


@pytest.mark.parametrize("city", ["lp", "olo", "wlg"])
def test_the_lattice_is_the_studys(city: str, built: Built) -> None:
    """The lattice sets every range and quintile, and reads other levels than the
    cells. The study kept its lattice for three cities, from its run with USGS scenes:
    Sentinel-2's indices compare in all three, temperature where USGS added no scene,
    albedo nowhere (top-of-atmosphere there)."""
    folder = live.root() / "open-arm" / city / "LFU"
    kept, log = (
        np.load(folder / "layers_lat.npz"),
        json.loads((folder / "guhvi_log.json").read_text()),
    )
    found = built(city)
    lattice = found["grids"]["lattice"]
    np.testing.assert_allclose(lattice.x, kept["LX"], atol=1e-9)
    np.testing.assert_allclose(lattice.y, kept["LY"], atol=1e-9)
    theirs = {"ndvi": -kept["ndvi_v"], "ndbi": kept["ndbi_v"]}
    if not log.get("landsat_usgs_added"):
        theirs["lst"] = kept["lst_v"]
    for layer, values in theirs.items():
        ours, mask = found["layers"][layer]["lattice"]
        both = (mask > 0) & (kept[f"{layer}_m"] > 0)
        np.testing.assert_array_equal(mask > 0, kept[f"{layer}_m"] > 0)
        largest = float(np.abs(ours[both] - values[both]).max())
        rmse = float(np.sqrt(((ours[both] - values[both]) ** 2).mean()))
        print(
            f"\n{city} {layer} on the lattice: RMSE {rmse:.6f}, largest {largest:.6f}"
        )
        if layer == "lst":
            assert largest <= SAME
        else:
            assert rmse <= INDEX_RMSE_FROM_40_M
            assert largest <= INDEX_LARGEST_FROM_40_M


@pytest.mark.parametrize("city", CITIES)
def test_against_legacy_itself_is_reported(city: str, built: Built) -> None:
    found = built(city)
    for layer, (table, column) in LEGACY.items():
        legacy = gpd.read_file(FIXTURES / f"{city}_R-A.gpkg", layer=table)
        centres = legacy.geometry.centroid
        bias, rmse, largest, n = _difference(
            _on(found, layer, centres.x, centres.y), legacy[column].to_numpy(float)
        )
        print(
            f"\n{city} {layer} against legacy: bias {bias:+.4f}, RMSE {rmse:.4f}, "
            f"largest {largest:.4f} on {n} of {len(legacy)} cells"
        )
        assert n > 0
