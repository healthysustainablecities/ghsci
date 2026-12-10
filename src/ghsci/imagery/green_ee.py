"""Green's yearly NDVI average, as legacy's Earth Engine expression and Earth Engine runs it.

Legacy (``global-indicators`` branch ``earth-engine`` @ ``9bdbad12``, ``lpugs_analysis``)
takes every ``S2_SR_HARMONIZED`` scene of the year under the cloud limit, masks it,
computes NDVI per scene and averages them. ``build`` writes that on the project's 50 m
grid, with the number of clear observations behind each pixel as a second band.

- **Mask** ``qa60``: ``QA60`` bits 10 and 11 clear (legacy's). ``scl``: the scene
  classification outside ``SCL_EXCLUDED``.
- **Grid:** 50 m in the project's metric CRS, on multiples of 50 m, over the bounds of the
  region simplified as Earth Engine's ``simplify(100)`` does.
- **Extent:** pixels whose centre is inside the exact region.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import ee
import numpy as np
import numpy.typing as npt
import rasterio
import shapely
from rasterio.features import geometry_mask
from rasterio.mask import raster_geometry_mask
from shapely.geometry.base import BaseGeometry

from ghsci.imagery import earth_engine_client
from ghsci.imagery.grid import Grid
from ghsci.imagery.scl import SCL_EXCLUDED
from ghsci.spatial.geo import reproject

#: Output pixel size, and legacy's tolerance over two: Earth Engine's ``simplify(100)``
#: of the planar region is a Douglas-Peucker of 50 m in the project's CRS.
RESOLUTION_M = 50.0
_SIMPLIFY_M = 50.0

COLLECTION = "COPERNICUS/S2_SR_HARMONIZED"
#: A scene is searched over the region plus this margin.
SEARCH_BUFFER_M = 1600.0
#: Changes whenever the expression does, so a stored raster is not reused across it.
RECIPE_VERSION = "ee-1"

_NO_DATA = -9999.0

Mask = Literal["qa60", "scl"]
MASK_OF_METHOD: dict[str, Mask] = {"legacy_ee": "qa60", "legacy_ee_scl": "scl"}


def grid(region: Any, crs: str) -> Grid:
    """The output grid of ``region`` (in ``crs``, metric)."""
    return Grid.covering(crs, region.simplify(_SIMPLIFY_M).bounds, RESOLUTION_M)


def inside(region: Any, g: Grid) -> npt.NDArray[np.bool_]:
    """The pixels of ``g`` whose centre is inside ``region`` (in ``g.crs``)."""
    return np.asarray(geometry_mask([region], g.shape, g.transform, invert=True))


def search_bounds(
    region_4326: BaseGeometry, crs: str
) -> tuple[float, float, float, float]:
    """EPSG:4326 bounds of ``region_4326`` buffered by ``SEARCH_BUFFER_M`` in ``crs``."""
    metric = reproject(region_4326, src_crs="EPSG:4326", dst_crs=crs)
    wide = reproject(
        shapely.buffer(metric, SEARCH_BUFFER_M), src_crs=crs, dst_crs="EPSG:4326"
    )
    w, s, e, n = wide.bounds
    return (w, s, e, n)


def _year(year: int, bounds: tuple[float, ...]) -> Any:
    """The year's scenes over ``bounds``: every lookup starts here, so none scans the
    whole collection."""
    return (
        ee.ImageCollection(COLLECTION)
        .filterBounds(ee.Geometry.Rectangle(list(bounds)))
        .filterDate(f"{year}-01-01", f"{year + 1}-01-01")
    )


def _scenes(year: int, bounds: tuple[float, ...], max_cloud_pct: float) -> Any:
    return _year(year, bounds).filter(
        ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", max_cloud_pct)
    )


def scene_ids(year: int, bounds: tuple[float, ...], max_cloud_pct: float) -> list[str]:
    """The ``PRODUCT_ID`` of every scene the expression averages, sorted."""
    earth_engine_client.connect()  # an expression cannot be built before it
    ids = earth_engine_client.info(
        _scenes(year, bounds, max_cloud_pct).aggregate_array("PRODUCT_ID")
    )
    return sorted(ids)


def _named(year: int, bounds: tuple[float, ...], ids: list[str]) -> Any:
    """Exactly the scenes ``ids`` names, among the year's over ``bounds`` (where
    ``scene_ids`` found them)."""
    return _year(year, bounds).filter(ee.Filter.inList("PRODUCT_ID", ids))


def images_by_product_id(
    year: int, bounds: tuple[float, ...], ids: list[str]
) -> list[str]:
    """The ``PRODUCT_ID`` of ``ids`` Earth Engine still holds, sorted."""
    if not ids:
        return []
    earth_engine_client.connect()  # an expression cannot be built before it
    named = _named(year, bounds, ids)
    return sorted(earth_engine_client.info(named.aggregate_array("PRODUCT_ID")))


def clear(image: Any, mask: Mask) -> Any:
    """Where ``image`` is clear under ``mask`` (heat's legacy routes use ``qa60``)."""
    if mask == "qa60":
        qa = image.select("QA60")
        return qa.bitwiseAnd(1 << 10).eq(0).And(qa.bitwiseAnd(1 << 11).eq(0))
    scl = image.select("SCL")
    clear = ee.Image.constant(1)
    for value in sorted(SCL_EXCLUDED):
        clear = clear.And(scl.neq(value))
    return clear


def build(
    year: int,
    bounds: tuple[float, ...],
    scene_ids: list[str],
    region_metric: BaseGeometry,
    g: Grid,
    mask: Mask,
    dest: Path,
) -> None:
    """Write a 2-band float32 GeoTIFF on ``g`` from exactly the scenes ``scene_ids``
    names (``scene_ids`` found them): the mean NDVI and the number of clear
    observations. Band 1 is NaN outside the region and where Earth Engine has no value."""

    def ndvi(image: Any) -> Any:
        masked = image.updateMask(clear(image, mask))
        return masked.divide(10000).normalizedDifference(["B8", "B4"])

    earth_engine_client.connect()  # an expression cannot be built before it
    scenes = _named(year, bounds, scene_ids).map(ndvi)
    image = (
        ee.Image.cat([scenes.mean().unmask(_NO_DATA), scenes.count().unmask(0)])
        .rename(["ndvi", "count"])
        .toFloat()
    )
    earth_engine_client.geotiff(
        image, g.crs, tuple(g.transform)[:6], g.width, g.height, dest
    )
    with rasterio.open(dest) as src:
        values, count = src.read(1), src.read(2)
    values = np.where(
        (values == _NO_DATA) | ~inside(region_metric, g), np.nan, values
    ).astype("float32")
    with rasterio.open(dest, "w", **g.profile(2, "float32", None)) as out:
        out.write(values, 1)
        out.write(np.maximum(count, 0).astype("float32"), 2)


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
