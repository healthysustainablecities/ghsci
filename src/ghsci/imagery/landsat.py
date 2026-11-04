"""Landsat 8 and 9 Collection 2 Level-2 scenes as land surface temperature and albedo.

Planetary Computer serves them to anyone; Earth Search's copy is requester-pays. A pixel
counts where ``QA_PIXEL`` has no fill, dilated cloud, cirrus, cloud, cloud shadow or water,
``QA_RADSAT`` no saturated band, and the thermal band a value. Both layers use the same
pixels. Albedo is Liang's (2001) shortwave formula for surface reflectance, with its
published constant and Smith's (2010) normalisation.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np

from ghsci.imagery import planetary, stac
from ghsci.imagery.composite import Layers
from ghsci.imagery.read import Grid, read_onto

COLLECTION = "landsat-c2-l2"
PLATFORMS = ("landsat-8", "landsat-9")

#: ``QA_PIXEL`` bits 0-4 (fill, dilated cloud, cirrus, cloud, cloud shadow) and 7 (water).
_NOT_CLEAR = 0b1001_1111

#: USGS Collection 2 Level-2 scale factors: Kelvin and surface reflectance.
_ST_SCALE, _ST_OFFSET = 0.00341802, 149.0
_SR_SCALE, _SR_OFFSET = 2.75e-05, -0.2
_KELVIN = 273.15

_ALBEDO_WEIGHTS = {
    "blue": 0.356,
    "red": 0.130,
    "nir08": 0.373,
    "swir16": 0.085,
    "swir22": 0.072,
}
_ALBEDO_CONSTANT, _ALBEDO_DIVISOR = -0.0018, 1.016


def search(bbox: tuple[float, ...], start: str, end: str) -> list[dict[str, Any]]:
    """The Tier 1 surface-temperature scenes sensed from ``start`` to ``end`` (ISO
    dates), by id."""
    body = {
        "collections": [COLLECTION],
        "bbox": list(bbox),
        "datetime": f"{start}T00:00:00Z/{end}T00:00:00Z",
        "query": {"platform": {"in": list(PLATFORMS)}},
        "limit": 200,
    }
    items = stac.search(f"{planetary.STAC_URL}/search", body, timeout_s=120)
    kept = [
        item
        for item in items
        if item["properties"].get("landsat:collection_category") == "T1"
        and item["properties"].get("landsat:correction") == "L2SP"
    ]
    return sorted(kept, key=lambda item: str(item["id"]))


def scene_reader(grid: Grid) -> Callable[[dict[str, Any]], Layers | None]:
    """A function from a scene to its land surface temperature (°C) and albedo on
    ``grid``; ``None`` for a scene with no clear pixel."""

    def scene(item: dict[str, Any]) -> Layers | None:
        def read(asset: str) -> Any:
            return read_onto(planetary.signed(item["assets"][asset]["href"]), grid)

        clear = (read("qa_pixel") & _NOT_CLEAR) == 0
        if not clear.any():
            return None
        clear &= read("qa_radsat") == 0
        thermal = read("lwir11").astype(np.float64)
        clear &= thermal > 0
        lst = thermal * _ST_SCALE + _ST_OFFSET - _KELVIN
        weighted = sum(
            weight * (read(asset).astype(np.float64) * _SR_SCALE + _SR_OFFSET)
            for asset, weight in _ALBEDO_WEIGHTS.items()
        )
        albedo = (weighted + _ALBEDO_CONSTANT) / _ALBEDO_DIVISOR
        return [(lst, clear), (albedo, clear)]

    return scene
