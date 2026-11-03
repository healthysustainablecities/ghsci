"""Two synthetic Sentinel-2 L2A scenes over a 400 m square and a fake STAC search,
for the GreennessLoader tests.

Scene A is clear: the west half has NDVI 2/3, the east half 0. Scene B has cloud
over the west half and NDVI 1/3 in the east half. So the composite is 2/3 in the
west (one observation per pixel) and 1/6 in the east (two).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import geopandas as gpd
import httpx
import numpy as np
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

CRS = "EPSG:32632"
WEST, NORTH, SIZE = 500_000.0, 5_000_400.0, 40  # 400 m square at 10 m
SCALE, OFFSET = 1e-4, -0.1  # Collection 1 reflectance


def utm_box(x0: float, x1: float) -> Any:
    """The square's full height from ``x0`` to ``x1`` metres east of its west
    edge, in EPSG:4326."""
    utm = box(WEST + x0, NORTH - 400, WEST + x1, NORTH)
    return gpd.GeoSeries([utm], crs=CRS).to_crs(4326).iloc[0]


def _tif(path: Path, pixels: np.ndarray) -> str:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=SIZE,
        height=SIZE,
        count=1,
        dtype=pixels.dtype,
        crs=CRS,
        transform=from_origin(WEST, NORTH, 10, 10),
    ) as dst:
        dst.write(pixels, 1)
    return str(path)


def _dn(reflectance: np.ndarray) -> np.ndarray:
    return np.round((reflectance - OFFSET) / SCALE).astype(np.uint16)


def _item(
    tmp: Path, name: str, scl: np.ndarray, nir: np.ndarray, red: np.ndarray
) -> dict[str, Any]:
    band = {"raster:bands": [{"scale": SCALE, "offset": OFFSET}]}
    return {
        "id": name,
        "properties": {"proj:code": CRS, "eo:cloud_cover": 10.0},
        "assets": {
            "scl": {"href": _tif(tmp / f"{name}_scl.tif", scl.astype(np.uint8))},
            "nir": {"href": _tif(tmp / f"{name}_nir.tif", _dn(nir))} | band,
            "red": {"href": _tif(tmp / f"{name}_red.tif", _dn(red))} | band,
        },
    }


def scenes(tmp: Path) -> list[dict[str, Any]]:
    """The two scenes as STAC items, out of id order (the loader sorts them)."""
    west = np.zeros((SIZE, SIZE), bool)
    west[:, : SIZE // 2] = True
    full = np.full((SIZE, SIZE), 1.0)
    a = _item(
        tmp,
        "S2A_a",
        np.full((SIZE, SIZE), 4),
        np.where(west, 0.5, 0.2),
        np.where(west, 0.1, 0.2),
    )
    b = _item(tmp, "S2B_b", np.where(west, 9, 4), 0.4 * full, 0.2 * full)
    return [b, a]


def fake_search(items: list[dict[str, Any]], bodies: list[dict[str, Any]]) -> Any:
    """``httpx.post`` against a STAC API that answers ``items`` in one page."""

    def search(url: str, *, json: dict[str, Any], timeout: float) -> httpx.Response:
        bodies.append(json)
        return httpx.Response(
            200,
            json={"features": items, "links": []},
            request=httpx.Request("POST", url),
        )

    return search
