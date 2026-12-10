"""Tier 4 (network-gated) — the heat replica with a USGS account: the Landsat scenes
Planetary Computer lacks and legacy's top-of-atmosphere albedo, read from USGS
(``ghsci.imagery.usgs``), against the parity study's arm that read the same USGS files
and against legacy itself.

Needs ``GHSCI_PARITY_DIR`` (as the other replica proofs) and a USGS account with the
Machine-to-Machine scope in ``GHSCI_USGS__USERNAME`` and
``GHSCI_USGS__M2M_TOKEN``. ``GHSCI_USGS_CITIES`` picks the cities (default: the
three the study ran with USGS files, Las Palmas, Olomouc and Wellington).

What must hold by construction: temperature and albedo are the study's USGS arm's to
the last digit, since both read the same pixels of the same USGS files by the same
rules. The comparison with legacy is printed: temperature there was the study's
measure of the missing scenes, albedo of the top-of-atmosphere input.
"""

from __future__ import annotations

import os
from typing import Any

import geopandas as gpd
import numpy as np
import pytest

from ghsci.imagery import usgs
from ghsci.settings.deployment import DeploymentConfig
from tests.integration import _legacy_heat_live as live
from tests.integration.test_legacy_heat_imagery_live import (
    SAME,
    STUDY_COLUMN,
    _difference,
    _on,
)

pytestmark = live.gates("a hot season of Landsat scenes from USGS")

CITIES = os.environ.get("GHSCI_USGS_CITIES", "lp,olo,wlg").split(",")
#: The study's arms that read USGS's files, on the measured level rule first.
WITH_USGS = ("LFXU", "LFU")
#: Legacy's own layer and column in the fixture.
LEGACY = {"lst": ("guhvi_lst", "lst"), "albedo": ("guhvi_lsa", "albedo")}


@pytest.fixture(scope="module")
def session() -> usgs.Session:
    credentials = DeploymentConfig().usgs.credentials()
    if credentials is None:
        pytest.skip("needs GHSCI_USGS__USERNAME and GHSCI_USGS__M2M_TOKEN")
    return usgs.Session(*credentials)


@pytest.fixture(scope="module")
def built(
    session: usgs.Session, tmp_path_factory: pytest.TempPathFactory
) -> dict[str, dict[str, Any]]:
    cities: dict[str, dict[str, Any]] = {}

    def build(city: str) -> dict[str, Any]:
        if city not in cities:
            found = live.city_setup(city)
            seen = live.satellite(found, tmp_path_factory.mktemp(city), session)
            print(
                f"\n{city}: {len(seen['details']['landsat_scene_ids'])} Landsat 8 "
                f"(temperature), {len(seen['details']['landsat_toa_scene_ids'])} "
                f"Level-1 (albedo), {seen['seconds']:.0f} s"
            )
            cities[city] = {"cells": found["grids"]["cells"], **seen}
        return cities[city]

    return build  # type: ignore[return-value]


@pytest.mark.parametrize("city", CITIES)
@pytest.mark.parametrize("layer", ["lst", "albedo"])
def test_with_usgs_the_layer_is_the_studys_usgs_arm(
    city: str, layer: str, built: Any
) -> None:
    studied = live.study(city, WITH_USGS)
    if studied is None:
        pytest.skip(f"the study ran no USGS arm for {city}")
    cells, log = studied
    found = built(city)
    ours = _on(found, layer, cells["cx"], cells["cy"])
    theirs = cells[STUDY_COLUMN[layer]].to_numpy(float)
    bias, rmse, largest, n = _difference(ours, theirs)
    print(
        f"\n{city} {layer} against the study's {log['arm']}: bias {bias:+.6f}, RMSE "
        f"{rmse:.6f}, largest {largest:.6f} on {n} of {len(cells)} cells"
    )
    np.testing.assert_array_equal(np.isfinite(ours), np.isfinite(theirs))
    assert largest <= SAME


@pytest.mark.parametrize("city", CITIES)
def test_with_usgs_against_legacy_itself_is_reported(city: str, built: Any) -> None:
    found = built(city)
    for layer, (table, column) in LEGACY.items():
        legacy = gpd.read_file(live.FIXTURES / f"{city}_R-A.gpkg", layer=table)
        centres = legacy.geometry.centroid
        bias, rmse, largest, n = _difference(
            _on(found, layer, centres.x, centres.y), legacy[column].to_numpy(float)
        )
        print(
            f"\n{city} {layer} with USGS against legacy: bias {bias:+.4f}, RMSE "
            f"{rmse:.4f}, largest {largest:.4f} on {n} of {len(legacy)} cells"
        )
        assert n > 0
