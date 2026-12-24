"""Landsat 8 and 9 Collection 2 scenes: their listings, their pixel lattice, and the
scale factors and albedo weights the heat replica reads them with
(``ghsci.imagery.legacy_heat``).

Planetary Computer serves the Level-2 files to anyone; Earth Search's copy is
requester-pays, and is used only to list what USGS published.
"""

from __future__ import annotations

from typing import Any

from ghsci.imagery import planetary, stac
from ghsci.imagery.read import Lattice

COLLECTION = "landsat-c2-l2"
PLATFORMS = ("landsat-8", "landsat-9")
#: Lists every scene USGS published; its files are requester-pays.
EARTH_SEARCH_URL = "https://earth-search.aws.element84.com/v1"
#: The pixels of every file of a Level-2 scene, the thermal band included.
RES_M = 30.0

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
ALBEDO_DIVISOR = 1.016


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
