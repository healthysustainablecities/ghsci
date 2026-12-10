"""Legacy's hot season: Terra's daily day-time land surface temperature (MOD11A1 v6.1,
Planetary Computer), the five calendar years before the target year.

Per month, each 1 km pixel keeps its hottest day of the five years, and the month is
the mean of those over the region. The season is the four consecutive months with the
highest mean, as legacy's Earth Engine script takes it.
"""

from __future__ import annotations

import calendar
import json
import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import shapely

from ghsci._hashing import tagged_digest
from ghsci.imagery import planetary, stac
from ghsci.imagery.chelsa import SEASON_MONTHS, hottest_start_month
from ghsci.imagery.grid import Grid
from ghsci.imagery.read import read_onto
from ghsci.spatial.geo import reproject

COLLECTION = "modis-11A1-061"
YEARS_BEFORE = 5
_TERRA = "MOD11A1"
_ASSET = "LST_Day_1km"
_PIXEL_M = 1000.0
_KELVIN_PER_DN = 0.02
_SEARCH_TIMEOUT_S = 120.0


def _month(item: dict[str, Any]) -> int:
    props = item["properties"]
    return int((props.get("start_datetime") or props["datetime"])[5:7])


def search(bbox: tuple[float, ...], year: int) -> list[dict[str, Any]]:
    """Terra's items over ``bbox`` (EPSG:4326) in the five calendar years before
    ``year``. Terra by item id: the ``platform`` property is empty for 2024.

    Raises ``ValueError`` naming the years, or the months of a year, with no item: a
    month's hottest day over fewer years is another month, and so another season."""
    found: dict[int, list[dict[str, Any]]] = {}
    for before in range(year - YEARS_BEFORE, year):
        body = {
            "collections": [COLLECTION],
            "bbox": list(bbox),
            "datetime": f"{before}-01-01/{before}-12-31",
            "limit": 1000,
        }
        items = stac.search(f"{planetary.STAC_URL}/search", body, _SEARCH_TIMEOUT_S)
        found[before] = [item for item in items if item["id"].startswith(_TERRA)]
    missing = [
        str(before) if not items else f"{before}-{month:02d}"
        for before, items in found.items()
        for month in ([0] if not items else range(1, 13))
        if month not in {_month(item) for item in items}
    ]
    if missing:
        raise ValueError(
            f"legacy's hot season for {year} needs MODIS for {year - YEARS_BEFORE} to "
            f"{year - 1}; the catalogue has none for {', '.join(missing)}"
        )
    return [item for items in found.values() for item in items]


def monthly_day_max(
    items: list[dict[str, Any]],
    region: Any,
    simplified: Any,
    crs: str,
    *,
    scale_m: float = _PIXEL_M,
    reads: int = 12,
    check: Callable[[], None] | None = None,
) -> list[float]:
    """January to December, in °C: each pixel's hottest day of the month over all
    ``items``, read on a grid of ``scale_m`` (legacy reduces at its grid's scale: 1 km,
    or 100 m for a small region), averaged over the pixels whose centre is inside
    ``simplified``, or over every pixel when none is. ``region`` and ``simplified`` are in ``crs``; ``check``
    is called before each read and may raise to stop. A month with no value over the
    region raises ``ValueError``."""
    grid = Grid.covering(crs, region.bounds, scale_m)
    x = grid.west + (np.arange(grid.width) + 0.5) * grid.res
    y = grid.north - (np.arange(grid.height) + 0.5) * grid.res
    inside = shapely.contains_xy(simplified, *np.meshgrid(x, y))
    if not inside.any():
        inside[:] = True

    def read(item: dict[str, Any]) -> tuple[int, npt.NDArray[np.float64]]:
        if check is not None:
            check()
        dn = read_onto(planetary.signed(item["assets"][_ASSET]["href"]), grid)
        return _month(item), np.where(dn == 0, np.nan, dn * _KELVIN_PER_DN - 273.15)

    hottest = np.full((12, *grid.shape), np.nan)
    with ThreadPoolExecutor(reads) as pool:
        for month, celsius in pool.map(read, items):
            hottest[month - 1] = np.fmax(hottest[month - 1], celsius)
    seen = np.isfinite(hottest[:, inside])
    empty = [calendar.month_name[m + 1] for m in range(12) if not seen[m].any()]
    if empty:
        raise ValueError(
            "legacy's hot season cannot be ranked: MODIS has no day-time temperature "
            f"over the region in {', '.join(empty)}"
        )
    return [float(np.nanmean(month[inside])) for month in hottest]


def kept(
    folder: Path | None,
    region: Any,
    simplified: Any,
    crs: str,
    year: int,
    *,
    scale_m: float = _PIXEL_M,
    refresh: bool = False,
    check: Callable[[], None] | None = None,
) -> list[float]:
    """``monthly_day_max`` for ``year`` at ``scale_m``, read once per region, year and
    scale: kept as a file
    under ``folder``, and read again only on ``refresh``. The five years are past, so a
    kept season does not expire. With no ``folder`` nothing is kept."""
    path = None
    if folder is not None:
        digest = tagged_digest(
            "modis_season", COLLECTION, year, region.wkb_hex, crs, scale_m
        )
        path = folder / "modis_season" / f"{digest}.json"
        if path.is_file() and not refresh:
            return [float(value) for value in json.loads(path.read_text())]
    bbox = reproject(region, src_crs=crs, dst_crs="EPSG:4326").bounds
    monthly = monthly_day_max(
        search(bbox, year), region, simplified, crs, scale_m=scale_m, check=check
    )
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_suffix(f".{os.getpid()}.tmp")
        staged.write_text(json.dumps(monthly))
        staged.replace(path)
    return monthly


def season(monthly: list[float], year: int) -> tuple[str, str]:
    """The first day of ``year``'s hottest four months and the day after their last,
    which is in the next year when the season crosses December."""
    start = hottest_start_month(monthly)
    months = start - 1 + SEASON_MONTHS
    return (
        f"{year}-{start:02d}-01",
        f"{year + months // 12}-{months % 12 + 1:02d}-01",
    )
