"""Heat's hot season and satellite layers, as legacy's Earth Engine code computes them.

Legacy (``global-indicators`` branch ``earth-engine`` @ ``9bdbad12``,
``_earth_engine_indicators.py``) is ported line by line; each function names the lines.

- **Geometry** (``legacy:850-860``): the region and its 1,600 m buffer, each dissolved and
  simplified by Earth Engine's ``simplify(maxError=100)``; scenes are searched over the
  simplified buffer's bounds.
- **Season** (``legacy:1186-1300``): MODIS ``MOD11A1`` day temperature of the five years
  before the study year; per calendar month the warmest pixel of those years
  (``qualityMosaic``) in the region, averaged over the simplified region at the grid's
  scale. The hottest four consecutive months are chosen from these twelve means
  (``modis.season``).
- **Layers** (``legacy:1340-1470``): the season's mean of Landsat 8 Level-2 temperature,
  Landsat 8 top-of-atmosphere albedo, and Sentinel-2 NDVI and NDBI, each with legacy's
  cloud mask, restricted to the pinned scenes. They are exported **unclipped**: the
  value of each band and its mask (Earth Engine's ``mask()``, taken before legacy's
  clip to the region), on both of legacy's output grids.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import ee
import numpy as np
import rasterio
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry

from ghsci.imagery import earth_engine_client
from ghsci.imagery.green_ee import clear
from ghsci.imagery.grid import Grid

Sensor = Literal["landsat_lst", "landsat_toa", "sentinel2"]
SensorLayer = Literal["landsat", "sentinel2"]

COLLECTIONS: dict[Sensor, str] = {
    "landsat_lst": "LANDSAT/LC08/C02/T1_L2",
    "landsat_toa": "LANDSAT/LC08/C02/T1_TOA",
    "sentinel2": "COPERNICUS/S2_SR_HARMONIZED",
}
MODIS = "MODIS/061/MOD11A1"
#: The sensors each layer is built from, and the bands it holds (values, in order).
SENSORS: dict[SensorLayer, tuple[Sensor, ...]] = {
    "landsat": ("landsat_lst", "landsat_toa"),
    "sentinel2": ("sentinel2",),
}
BANDS: dict[SensorLayer, tuple[str, ...]] = {
    "landsat": ("lst", "albedo"),
    "sentinel2": ("ndvi", "ndbi"),
}
#: Changes whenever an expression does, so a stored layer is not reused across it.
RECIPE_VERSION = "heat-ee-1"
#: ``legacy:858-859``.
SIMPLIFY_M = 100
#: ``legacy`` Sentinel-2 search: ``CLOUDY_PIXEL_PERCENTAGE`` under 90.
MAX_CLOUD_PCT = 90
_ID = "system:index"
_NO_DATA = -9999.0


@dataclass(frozen=True)
class Geometries:
    """Legacy's geometries, as Earth Engine objects: ``region`` (dissolved),
    ``simplified`` (``region`` simplified) and ``search`` (the simplified buffer's
    bounds)."""

    region: Any
    simplified: Any
    search: Any


def geometries(region_4326: BaseGeometry, buffered_4326: BaseGeometry) -> Geometries:
    """``legacy:850-860`` for the region and its 1,600 m buffer (EPSG:4326, planar)."""
    earth_engine_client.connect()  # an expression cannot be built before it

    def planar(shape: BaseGeometry) -> Any:
        # geemap.gdf_to_ee(..., geodesic=False) then .geometry(1): one planar geometry
        return ee.Geometry(mapping(shape), "EPSG:4326", False)

    region, buffered = planar(region_4326), planar(buffered_4326)
    return Geometries(
        region=region,
        simplified=region.simplify(maxError=SIMPLIFY_M),
        search=buffered.simplify(maxError=SIMPLIFY_M).bounds(),
    )


def monthly_day_max(g: Geometries, year: int, scale_m: float) -> list[float]:
    """``legacy:1186-1262``: per calendar month, the mean over the simplified region of
    the warmest MODIS day temperature (°C) of the five years before ``year``; twelve
    values, January first, in one request. A month without a value raises (legacy
    skips it as a season start)."""
    modis = (
        ee.ImageCollection(MODIS)
        .filterDate(f"{year - 5}-01-01", f"{year}-01-01")
        .filterBounds(g.simplified)
        .select(["LST_Day_1km"])
        .map(
            lambda image: image.addBands(
                image.select("LST_Day_1km")
                .multiply(0.02)
                .subtract(273.15)
                .rename("LST")
            )
        )
    )

    def month(m: Any) -> Any:
        mosaic = (
            modis.filter(ee.Filter.calendarRange(m, m, "month"))
            .map(lambda image: image.clip(g.region))
            .qualityMosaic("LST")
        )
        return (
            mosaic.select("LST")
            .reduceRegion(
                reducer=ee.Reducer.mean(),
                geometry=g.simplified,
                scale=scale_m,
                bestEffort=True,
            )
            .get("LST")
        )

    means = earth_engine_client.info(ee.List.sequence(1, 12).map(month))
    missing = [str(m + 1) for m, value in enumerate(means) if value is None]
    if missing:
        raise ValueError(
            f"MODIS has no day temperature in the region for month {', '.join(missing)}"
            f" of {year - 5} to {year - 1}"
        )
    return [float(value) for value in means]


def _collection(sensor: Sensor, window: tuple[str, str], g: Geometries) -> Any:
    """``legacy:1347``, ``1392``, ``1424``: the season's scenes over the search box."""
    scenes = (
        ee.ImageCollection(COLLECTIONS[sensor])
        .filterDate(*window)
        .filterBounds(g.search)
    )
    if sensor == "sentinel2":
        scenes = scenes.filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", MAX_CLOUD_PCT))
    return scenes


def scene_ids(sensor: Sensor, window: tuple[str, str], g: Geometries) -> list[str]:
    """The ids of every scene legacy averages for ``sensor`` in ``window``, sorted."""
    ids = earth_engine_client.info(_collection(sensor, window, g).aggregate_array(_ID))
    return sorted(ids)


def _named(
    sensor: Sensor, window: tuple[str, str], g: Geometries, ids: list[str]
) -> Any:
    return _collection(sensor, window, g).filter(ee.Filter.inList(_ID, ids))


def held(
    sensor: Sensor, window: tuple[str, str], g: Geometries, ids: list[str]
) -> list[str]:
    """The ``ids`` Earth Engine still serves, sorted."""
    if not ids:
        return []
    return sorted(
        earth_engine_client.info(_named(sensor, window, g, ids).aggregate_array(_ID))
    )


def _lst(image: Any) -> Any:
    """``legacy:1340-1376``: Level-2 QA bits 0-4 and saturation clear; °C."""
    clear_sky = image.select("QA_PIXEL").bitwiseAnd(0b11111).eq(0)
    unsaturated = image.select("QA_RADSAT").eq(0)
    kelvin = image.select("ST_B10").multiply(0.00341802).add(149.0)
    return (
        kelvin.subtract(273.15)
        .rename("lst")
        .updateMask(clear_sky)
        .updateMask(unsaturated)
    )


def _albedo(image: Any) -> Any:
    """``legacy:1389-1415``: top-of-atmosphere QA bit 3 clear; Liang's albedo with
    legacy's constant."""
    masked = image.updateMask(image.select("QA_PIXEL").bitwiseAnd(1 << 3).eq(0))
    return masked.expression(
        "((0.356*blue)+(0.130*red)+(0.373*nir)+(0.085*swir)+(0.072*swir2)- 0.018)"
        "/ 1.016",
        {
            "blue": masked.select("B2"),
            "red": masked.select("B4"),
            "nir": masked.select("B5"),
            "swir": masked.select("B6"),
            "swir2": masked.select("B7"),
        },
    ).rename("albedo")


def _optical(image: Any) -> Any:
    """``legacy:1421-1465``: QA60 clear, reflectance; NDVI and NDBI."""
    masked = image.updateMask(clear(image, "qa60")).divide(10000)
    nir, red, swir = masked.select("B8"), masked.select("B4"), masked.select("B11")
    return ee.Image.cat(
        [
            nir.subtract(red).divide(nir.add(red)).rename("ndvi"),
            swir.subtract(nir).divide(swir.add(nir)).rename("ndbi"),
        ]
    )


def _means(
    layer: SensorLayer,
    window: tuple[str, str],
    g: Geometries,
    ids: dict[str, list[str]],
) -> list[Any]:
    """The layer's season means, one image per band, unclipped."""
    if layer == "landsat":
        return [
            _named("landsat_lst", window, g, ids["landsat_lst"]).map(_lst).mean(),
            _named("landsat_toa", window, g, ids["landsat_toa"]).map(_albedo).mean(),
        ]
    both = _named("sentinel2", window, g, ids["sentinel2"]).map(_optical)
    return [both.select("ndvi").mean(), both.select("ndbi").mean()]


def build(
    layer: SensorLayer,
    window: tuple[str, str],
    g: Geometries,
    ids: dict[str, list[str]],
    grids: dict[str, Grid],
    dest: Path,
) -> list[str]:
    """``layer``'s season on each of ``grids``, as ``dest/<grid>.tif``: each band's
    value (NaN where Earth Engine has none) then its mask, float64, as
    ``legacy_heat.write_grids`` writes them. Returns the bands' names."""
    names = BANDS[layer]
    stack = []
    for name, mean in zip(names, _means(layer, window, g, ids), strict=True):
        value = mean.rename(name)
        stack += [
            value.unmask(_NO_DATA).toDouble(),
            value.mask().rename(f"{name}_mask").unmask(0).toDouble(),
        ]
    image = ee.Image.cat(stack)
    bands = [band for name in names for band in (name, f"{name}_mask")]
    for grid_name, grid in grids.items():
        out = dest / f"{grid_name}.tif"
        earth_engine_client.geotiff(
            image, grid.crs, tuple(grid.transform)[:6], grid.width, grid.height, out
        )
        with rasterio.open(out) as src:
            read = src.read().astype(np.float64)
        values = read[0::2]
        values[values == _NO_DATA] = np.nan
        read[0::2] = values
        with rasterio.open(
            out, "w", **grid.profile(len(bands), "float64", None)
        ) as dst:
            dst.write(read)
    return bands


__all__ = [
    "BANDS",
    "COLLECTIONS",
    "Geometries",
    "RECIPE_VERSION",
    "SENSORS",
    "build",
    "geometries",
    "held",
    "monthly_day_max",
    "scene_ids",
]
