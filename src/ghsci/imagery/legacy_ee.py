"""Legacy's annual NDVI raster without Earth Engine (ADR 0019, the ``legacy_ee`` profile).

Legacy computes it inside Earth Engine (``global-indicators`` branch ``earth-engine`` @
``9bdbad12``, ``lpugs_analysis``), defects included, and this module reproduces each step
as Earth Engine evaluates it. The rules were measured on Earth Engine in the parity
study, and ``tests/fixtures/legacy_ee`` holds its seven reference runs.

- **Scenes:** every Sentinel-2 L2A scene of the year under the tile's cloud limit,
  duplicate generations included, as the loader's search returns them.
- **Cloud mask:** ``QA60`` bits 10 and 11, which are the bands of ``MSK_CLASSI_B00`` in the
  same product's public Google Cloud copy, taken at 60 m at each output pixel's centre.
  ``QA60`` is empty for scenes sensed from 2022-01-25 to 2024-02-27, so legacy masks nothing
  there and neither does this. Earlier scenes have no ``MSK_CLASSI`` (their ``QA60`` came
  from GML masks) and are left out, as are the few later ones Earth Engine does not hold.
- **Values:** a 50 m request reads ``S2_SR_HARMONIZED``'s 40 m pyramid level, the mean of
  each 4 x 4 block of 10 m pixels counted from the tile's corner, over the valid pixels
  (digital number above 0), of reflectance clamped at 0; the block is taken at each output
  pixel's centre.
- **Composite:** NDVI per scene, then the mean over the scenes not masked.
- **Grid:** 50 m in the project's metric CRS, on multiples of 50 m, over the bounds of the
  region simplified as Earth Engine's ``simplify(100)`` does.
- **Extent:** pixels whose centre is inside the exact region (``rasterio.mask``).
- **Zonal mean:** the plain mean of the valid pixels whose centre is inside the geometry
  (PostGIS ``ST_Clip``, which rasterises the same way).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import numpy.typing as npt
import rasterio
from pyproj import Transformer
from rasterio.features import geometry_mask
from rasterio.io import MemoryFile
from rasterio.mask import raster_geometry_mask
from rasterio.windows import Window

from ghsci.imagery.composite import normalised_difference, reflectance
from ghsci.imagery.read import READ_RETRY, Grid, read_with_retry
from ghsci.imagery.stac import item_crs
from ghsci.retrying import retry_transient

#: Output pixel size, and legacy's tolerance over two: Earth Engine's ``simplify(100)``
#: of the planar region is a Douglas-Peucker of 50 m in the project's CRS.
RESOLUTION_M = 50.0
_SIMPLIFY_M = 50.0

_NATIVE_M = 10
_BLOCK = 4  # 40 m pyramid level, in native pixels
_QA60_M = 60

#: ``QA60`` is empty for scenes sensed in [first, last).
QA60_EMPTY = ("2022-01-25", "2024-02-28")

_BUCKET = "gcp-public-data-sentinel-2"
_LIST_URL = f"https://storage.googleapis.com/storage/v1/b/{_BUCKET}/o"
_FILE_URL = f"https://storage.googleapis.com/{_BUCKET}/"

#: JP2OpenJPEG read from several threads returned all-zero masks, with no error.
_JP2_LOCK = threading.Lock()


def grid(region: Any, crs: str) -> Grid:
    """The output grid of ``region`` (in ``crs``, metric)."""
    return Grid.covering(crs, region.simplify(_SIMPLIFY_M).bounds, RESOLUTION_M)


def inside(region: Any, g: Grid) -> npt.NDArray[np.bool_]:
    """The pixels of ``g`` whose centre is inside ``region`` (in ``g.crs``)."""
    return np.asarray(geometry_mask([region], g.shape, g.transform, invert=True))


def _get(url: str, **kwargs: Any) -> httpx.Response:
    def attempt() -> httpx.Response:
        response = httpx.get(url, timeout=60, **kwargs)
        response.raise_for_status()
        return response

    return retry_transient(attempt, policy=READ_RETRY, retry_on=httpx.HTTPError)


def _classi_href(product_uri: str) -> str | None:
    """``MSK_CLASSI_B00`` of a product in the public bucket: the same product, else
    the same datatake and tile under another generation."""
    product = product_uri.removesuffix(".SAFE")
    parts = product.split("_")
    tile = parts[5][1:]
    base = f"L2/tiles/{tile[:2]}/{tile[2]}/{tile[3:]}/"
    for prefix in (f"{base}{product}.SAFE/GRANULE/", base + "_".join(parts[:6])):
        found = _get(_LIST_URL, params={"prefix": prefix, "maxResults": 1000}).json()
        names = (str(o["name"]) for o in found.get("items", []))
        masks = sorted(n for n in names if n.endswith("MSK_CLASSI_B00.jp2"))
        if masks:
            return _FILE_URL + masks[-1]
    return None


def _flagged(
    item: dict[str, Any],
    x: npt.NDArray[np.float64],
    y: npt.NDArray[np.float64],
) -> npt.NDArray[np.bool_] | None:
    """True where ``QA60`` flags cloud or cirrus at the points ``x, y`` (metres from the
    tile's corner, east and south); ``None`` for a scene with no ``MSK_CLASSI``."""
    if QA60_EMPTY[0] <= str(item["properties"]["datetime"])[:10] < QA60_EMPTY[1]:
        return np.zeros(x.shape, bool)
    href = _classi_href(item["properties"]["s2:product_uri"])
    if href is None:
        return None
    col, row = (np.floor(v / _QA60_M).astype(np.int64) for v in (x, y))
    c0, r0 = int(col.min()), int(row.min())
    window = Window(c0, r0, int(col.max()) - c0 + 1, int(row.max()) - r0 + 1)
    blob = _get(href).content  # about 10 KB, so whole
    with _JP2_LOCK, MemoryFile(blob) as memory, memory.open() as src:
        opaque, cirrus = (
            src.read(band, window=window, boundless=True, fill_value=0)
            for band in (1, 2)
        )
    return np.asarray((opaque > 0) | (cirrus > 0))[row - r0, col - c0]


def _pyramid_40m(
    item: dict[str, Any], asset: str, dn: npt.NDArray[Any]
) -> npt.NDArray[np.float64]:
    """The mean of each 4 x 4 block's valid reflectances, NaN for a block with none."""
    valid = dn > 0
    values = np.maximum(reflectance(item, asset, dn.astype(np.float64)), 0.0)
    clamped = np.where(valid, values, 0.0)
    shape = (dn.shape[0] // _BLOCK, _BLOCK, dn.shape[1] // _BLOCK, _BLOCK)
    total = clamped.reshape(shape).sum(axis=(1, 3))
    count = valid.reshape(shape).sum(axis=(1, 3))
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(count > 0, total / count, np.nan)


def _band(
    item: dict[str, Any],
    asset: str,
    x: npt.NDArray[np.float64],
    y: npt.NDArray[np.float64],
) -> npt.NDArray[np.float64]:
    """A band's 40 m level at the points ``x, y`` (metres from the tile's corner)."""
    size = _NATIVE_M * _BLOCK
    col, row = (np.floor(v / size).astype(np.int64) for v in (x, y))
    c0, r0 = int(col.min()), int(row.min())
    window = Window(
        c0 * _BLOCK,
        r0 * _BLOCK,
        (int(col.max()) - c0 + 1) * _BLOCK,
        (int(row.max()) - r0 + 1) * _BLOCK,
    )
    dn = read_with_retry(
        item["assets"][asset]["href"],
        lambda src: src.read(1, window=window, boundless=True, fill_value=0),
    )
    return _pyramid_40m(item, asset, dn)[row - r0, col - c0]


def scene_reader(
    g: Grid, without_mask: list[str]
) -> Callable[
    [dict[str, Any]], tuple[npt.NDArray[np.float64], npt.NDArray[np.bool_]] | None
]:
    """A function from a scene to its NDVI on ``g`` and the pixels not masked, or
    ``None`` when no pixel is left. A scene with no mask joins ``without_mask``."""
    east = g.west + (np.arange(g.width) + 0.5) * g.res
    north = g.north - (np.arange(g.height) + 0.5) * g.res
    centres = np.meshgrid(east, north)

    def scene(
        item: dict[str, Any],
    ) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.bool_]] | None:
        px, py = Transformer.from_crs(g.crs, item_crs(item), always_xy=True).transform(
            *centres
        )
        transform = item["assets"]["red"]["proj:transform"]
        x, y = px - transform[2], transform[5] - py
        flagged = _flagged(item, x, y)
        if flagged is None:
            without_mask.append(str(item["id"]))
            return None
        if flagged.all():
            return None
        ndvi = normalised_difference(_band(item, "nir", x, y), _band(item, "red", x, y))
        return ndvi, ~flagged

    return scene


def centre_means(
    composite: Path, geometries: list[Any], threshold: float
) -> dict[str, npt.NDArray[np.float64]]:
    """Per geometry (EPSG:4326), over the pixels whose centre is inside it: the mean
    NDVI of the valid ones, the share that is valid, and the share of the valid ones
    at or above ``threshold``. NaN for a geometry with no such pixel."""
    import geopandas as gpd

    stats = {k: np.full(len(geometries), np.nan) for k in ("ndvi", "valid", "green")}
    with rasterio.open(composite) as src:
        ndvi = src.read(1)
        projected = gpd.GeoSeries(geometries, crs="EPSG:4326").to_crs(src.crs)
        for i, geometry in enumerate(projected):
            try:
                keep, _, window = raster_geometry_mask(
                    src, [geometry], crop=True, invert=True
                )
            except ValueError:  # beyond the raster
                continue
            values = ndvi[window.toslices()][keep]
            seen = values[np.isfinite(values)]
            if values.size:
                stats["valid"][i] = seen.size / values.size
            if seen.size:
                stats["ndvi"][i] = seen.mean(dtype=np.float64)
                stats["green"][i] = (seen >= threshold).mean()
    return stats


__all__ = [
    "QA60_EMPTY",
    "RESOLUTION_M",
    "centre_means",
    "grid",
    "inside",
    "scene_reader",
]
