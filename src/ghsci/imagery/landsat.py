"""Landsat 8 and 9 Collection 2 Level-2 scenes as land surface temperature and albedo.

Planetary Computer serves them to anyone; Earth Search's copy is requester-pays. A pixel
counts where ``QA_PIXEL`` has no fill, dilated cloud, cirrus, cloud, cloud shadow or water,
``QA_RADSAT`` no saturated band, and the thermal band a value. Both layers use the same
pixels. Albedo is Liang's (2001) shortwave formula for surface reflectance, with its
published constant and Smith's (2010) normalisation.

A scene is read on its own 30 m pixels, a block at a time through the image block store
(``ghsci.imagery.read``), and moved onto the grid in memory: nothing is warped remotely,
and a block is downloaded once per machine.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt

from ghsci.imagery import planetary, stac
from ghsci.imagery.composite import Layers
from ghsci.imagery.grid import Grid
from ghsci.imagery.read import Lattice, common_grid, read_window, tile_window

if TYPE_CHECKING:
    from ghsci.caching import Cache

COLLECTION = "landsat-c2-l2"
PLATFORMS = ("landsat-8", "landsat-9")
#: Lists every scene USGS published; its files are requester-pays.
EARTH_SEARCH_URL = "https://earth-search.aws.element84.com/v1"
#: The pixels of every file of a Level-2 scene, the thermal band included.
RES_M = 30.0

#: ``QA_PIXEL`` bits 0-4 (fill, dilated cloud, cirrus, cloud, cloud shadow) and 7 (water).
NOT_CLEAR = 0b1001_1111

#: USGS Collection 2 Level-2 scale factors: Kelvin and surface reflectance.
ST_SCALE, ST_OFFSET = 0.00341802, 149.0
SR_SCALE, SR_OFFSET = 2.75e-05, -0.2
KELVIN = 273.15

ALBEDO_WEIGHTS = {
    "blue": 0.356,
    "red": 0.130,
    "nir08": 0.373,
    "swir16": 0.085,
    "swir22": 0.072,
}
ALBEDO_CONSTANT, ALBEDO_DIVISOR = -0.0018, 1.016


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


def items_by_id(ids: list[str]) -> list[dict[str, Any]]:
    """The scenes named by ``ids``, in that order; one the catalogue no longer holds
    is absent."""
    return stac.by_id(f"{planetary.STAC_URL}/search", COLLECTION, ids, timeout_s=120)


def _landsat_8_scene(item: dict[str, Any]) -> str | None:
    """A Landsat 8 Tier 1 Level-2 scene by path, row and day; ``None`` for another."""
    props = item["properties"]
    if (
        props.get("platform") != "landsat-8"
        or props.get("landsat:collection_category") != "T1"
        or props.get("landsat:correction") != "L2SP"
    ):
        return None
    path, row = props["landsat:wrs_path"], props["landsat:wrs_row"]
    return f"LC08 {path}/{row} {str(props['datetime'])[:10]}"


def _earth_search(
    bbox: tuple[float, ...], start: str, end: str
) -> list[dict[str, Any]]:
    body = {
        "collections": [COLLECTION],
        "bbox": list(bbox),
        "datetime": f"{start}T00:00:00Z/{end}T00:00:00Z",
        "limit": 200,
    }
    return stac.search(f"{EARTH_SEARCH_URL}/search", body, timeout_s=120)


def listed_by_usgs(
    bbox: tuple[float, ...], start: str, end: str
) -> list[dict[str, Any]]:
    """Every Landsat 8 Tier 1 scene USGS published from ``start`` to ``end``, with or
    without surface temperature, by id: Earth Search lists them all, with each scene's
    grid."""
    kept = [
        item
        for item in _earth_search(bbox, start, end)
        if item["properties"].get("platform") == "landsat-8"
        and item["properties"].get("landsat:collection_category") == "T1"
    ]
    return sorted(kept, key=lambda item: str(item["id"]))


def missing_from_planetary(
    bbox: tuple[float, ...],
    start: str,
    end: str,
    items: list[dict[str, Any]],
    listed: list[dict[str, Any]] | None = None,
) -> list[str]:
    """The Landsat 8 scenes of ``start`` to ``end`` that USGS published and ``items``
    (Planetary Computer's) do not hold, each as ``LC08 <path>/<row> <day>``. They are
    listed from Earth Search's copy of the same collection (``listed``, when already
    asked), whose files need an account to read."""
    if listed is None:
        listed = _earth_search(bbox, start, end)
    held = {_landsat_8_scene(item) for item in items}
    return sorted({scene for scene in map(_landsat_8_scene, listed) if scene} - held)


def lattice(item: dict[str, Any]) -> Lattice:
    """A scene's pixels: its CRS, its top-left corner (west, north), and its height and
    width, as the item says them. Every file of a scene shares them."""
    props = item["properties"]
    for field in ("proj:transform", "proj:shape"):
        if field not in props:
            raise ValueError(f"{item['id']}: the scene has no {field}")
    try:
        crs = stac.item_crs(item)
    except KeyError:
        raise ValueError(f"{item['id']}: the scene has no CRS") from None
    west, north = props["proj:transform"][2], props["proj:transform"][5]
    height, width = props["proj:shape"]
    return crs, float(west), float(north), int(height), int(width)


def covering_grid(
    items: list[dict[str, Any]], bounds: tuple[float, float, float, float]
) -> Grid:
    """The 30 m grid over ``bounds`` (EPSG:4326) on the pixels most of ``items`` have
    (``ghsci.imagery.read.common_grid``). A scene of the next UTM zone is moved onto it
    in memory."""
    return common_grid([lattice(item) for item in items], bounds, RES_M)


def scene_reader(
    grid: Grid, *, blocks: Cache | None = None
) -> Callable[[dict[str, Any]], Layers | None]:
    """A function from a scene to its land surface temperature (°C) and albedo on
    ``grid``; ``None`` for a scene with no clear pixel, or none of the grid's.

    The quality band is read first, and says which blocks of the other files hold a
    pixel to use: a cloudy block is not downloaded, and nor is one in ``blocks``
    (``ghsci.imagery.read.block_store``). A pixel the scene does not hold is not clear.
    """

    def scene(item: dict[str, Any]) -> Layers | None:
        found = tile_window(grid, lattice(item))
        if found is None:
            return None
        rows, cols, inside, window = found
        r = np.broadcast_to(rows, grid.shape)[inside]
        c = np.broadcast_to(cols, grid.shape)[inside]

        def read(asset: str, where: npt.NDArray[np.bool_] | None = None) -> Any:
            href = planetary.signed(item["assets"][asset]["href"])
            return read_window(href, window, where, blocks=blocks)

        def on_grid(pixels: npt.NDArray[Any], empty: Any) -> npt.NDArray[Any]:
            out = np.full(grid.shape, empty, pixels.dtype)
            out[inside] = pixels[r, c]
            return out

        clear = (read("qa_pixel") & NOT_CLEAR) == 0
        if not clear.any():
            return None
        clear &= read("qa_radsat", clear) == 0
        thermal = read("lwir11", clear).astype(np.float64)
        clear &= thermal > 0
        lst = thermal * ST_SCALE + ST_OFFSET - KELVIN
        weighted = sum(
            weight * (read(asset, clear).astype(np.float64) * SR_SCALE + SR_OFFSET)
            for asset, weight in ALBEDO_WEIGHTS.items()
        )
        albedo = (weighted + ALBEDO_CONSTANT) / ALBEDO_DIVISOR
        seen = on_grid(clear, False)
        return [(on_grid(lst, np.nan), seen), (on_grid(albedo, np.nan), seen)]

    return scene
