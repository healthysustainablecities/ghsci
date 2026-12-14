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
- **Heat's own inputs** (``legacy:1474-1669``): the climate zone rank, WorldPop's two
  age rates and the two deprivation assets, exported unclipped as the layers are; the
  coastline polygons for the land share; and the inputs' ranges (``legacy:1676-1923``)
  in one request.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import ee
import shapely
from shapely.geometry import mapping
from shapely.geometry.base import BaseGeometry

from ghsci.imagery import earth_engine_client, legacy_grid
from ghsci.imagery.green_ee import clear
from ghsci.imagery.grid import Grid
from ghsci.spatial.geo import reproject

Sensor = Literal["landsat_lst", "landsat_toa", "sentinel2"]
SensorLayer = Literal["landsat", "sentinel2"]

COLLECTIONS: dict[Sensor, str] = {
    "landsat_lst": "LANDSAT/LC08/C02/T1_L2",
    "landsat_toa": "LANDSAT/LC08/C02/T1_TOA",
    "sentinel2": "COPERNICUS/S2_SR_HARMONIZED",
}
MODIS = "MODIS/061/MOD11A1"
#: Heat's own inputs (``legacy:976``, ``1477``, ``1503``, ``1658-1659``). The
#: ``GUHVI`` assets are a third party's.
_GUHVI = "projects/ee-global-indicators/assets/GUHVI"
ASSETS = {
    "shdi": f"{_GUHVI}/SHDI",
    "imr": f"{_GUHVI}/IMR",
    "coastlines": f"{_GUHVI}/OpenStreetMap_GlobalCoastlines",
}
LCZ = "RUB/RUBCLIM/LCZ/global_lcz_map/latest"
WORLDPOP = "WorldPop/GP/100m/pop_age_sex_cons_unadj"
InputCollection = Literal["lcz", "worldpop"]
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
RECIPE_VERSION = "heat-ee-2"
#: ``legacy:858-859``.
SIMPLIFY_M = 100
#: ``legacy`` Sentinel-2 search: ``CLOUDY_PIXEL_PERCENTAGE`` under 90.
MAX_CLOUD_PCT = 90
_ID = "system:index"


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
    ``legacy_grid.write_grids`` writes them. Returns the bands' names."""
    return _export(
        dict(zip(BANDS[layer], _means(layer, window, g, ids), strict=True)),
        grids,
        dest,
    )


def _footprint(grid: Grid) -> Any:
    """``grid`` one cell wider on each side, as an EPSG:4326 box: Earth Engine reads
    nothing of a global image (SHDI, IMR) on a grid in a CRS that cannot hold the
    globe (EPSG:5635) unless the image is bounded first; no value on the grid
    changes."""
    wider = shapely.box(
        grid.west - grid.res,
        grid.north - grid.res * (grid.height + 1),
        grid.west + grid.res * (grid.width + 1),
        grid.north + grid.res,
    )
    degrees = reproject(wider, src_crs=grid.crs, dst_crs="EPSG:4326")
    return ee.Geometry.Rectangle(list(degrees.bounds), "EPSG:4326", False)


def _export(images: dict[str, Any], grids: dict[str, Grid], dest: Path) -> list[str]:
    """Each of ``images`` (unclipped but for the grid's footprint) on each grid as
    ``dest/<grid>.tif`` in ``legacy_grid``'s layout, read as legacy reads its cells
    (``earth_engine_client.cells``): its value, NaN where Earth Engine has none,
    then its mask."""
    names = legacy_grid.band_names(images)
    for grid_name, grid in grids.items():
        box, stack = _footprint(grid), []
        for name, image in images.items():
            value = image.clip(box).rename(name)
            stack += [
                value.toDouble(),
                value.mask().rename(f"{name}_mask").unmask(0).toDouble(),
            ]
        read = earth_engine_client.cells(ee.Image.cat(stack), grid, names)
        legacy_grid.write_grid(dest / f"{grid_name}.tif", grid, read)
    return names


def asset_versions() -> dict[str, str]:
    """When each of ``ASSETS`` was last updated, Earth Engine's ``updateTime``: their
    pin (an asset keeps its id when it is replaced)."""
    return {
        key: str(earth_engine_client.asset(asset)["updateTime"])
        for key, asset in ASSETS.items()
    }


def _images(name: InputCollection) -> Any:
    return ee.ImageCollection(LCZ if name == "lcz" else WORLDPOP)


def collection_ids(name: InputCollection, g: Geometries) -> list[str]:
    """The ids of ``name``'s images over the search box, sorted: the pin of a
    collection legacy mosaics."""
    found = _images(name).filterBounds(g.search).aggregate_array(_ID)
    return sorted(earth_engine_client.info(found))


def _pinned(name: InputCollection, ids: list[str]) -> Any:
    return _images(name).filter(ee.Filter.inList(_ID, ids))


def _lcz(ids: list[str]) -> Any:
    """``legacy:1477-1483``, ``1840-1870``: the zone map's mosaic, as heat ranks."""
    from ghsci.imagery import lcz

    order = [int(lcz.RANK[zone]) for zone in range(1, 18)]
    return (
        _pinned("lcz", ids)
        .mosaic()
        .select("LCZ_Filter")
        .remap(list(range(1, 18)), order)
    )


def _sum(image: Any, bands: list[str]) -> Any:
    return image.select(bands).reduce(ee.Reducer.sum())


def _popv(image: Any) -> Any:
    """``legacy:1512-1545``: people under 5 or 65 and over, per 100 people."""
    ages = [f"{s}_{a}" for s in "MF" for a in (0, 1, 65, 70, 75, 80)]
    return _sum(image, ages).divide(image.select("population")).multiply(100)


def _cdr(image: Any) -> Any:
    """``legacy:1564-1628``: children (under 15) per 100 people aged 15 to 64."""
    total = image.select("population")
    children = [f"{s}_{a}" for s in "MF" for a in (0, 1, 5, 10)]
    working = [f"{s}_{a}" for s in "MF" for a in range(15, 65, 5)]
    return (
        _sum(image, children)
        .divide(total)
        .divide(_sum(image, working).divide(total))
        .multiply(100)
    )


def _nonzero(image: Any) -> Any:
    """``legacy:1553-1557``, ``1646-1650``: a value of 0 counts as none."""
    return image.updateMask(image.neq(0))


def _ages(ids: list[str]) -> tuple[Any, Any]:
    """``legacy:1503-1650``: each WorldPop image's two rates, mosaicked, 0 masked."""
    images = _pinned("worldpop", ids)
    popv = images.map(lambda image: _popv(image).rename("v")).mosaic()
    cdr = images.map(lambda image: _cdr(image).rename("v")).mosaic()
    return _nonzero(popv), _nonzero(cdr)


def inputs(
    ids: dict[str, list[str]], grids: dict[str, Grid], dest: Path, region: Any
) -> list[str]:
    """Heat's own inputs (``lcz``, ``popv``, ``cdr``, ``shdi``, ``imr``) from the
    pinned images (``ids["lcz"]``, ``ids["worldpop"]``), unclipped, on each of
    ``grids`` as ``build`` writes a layer; and ``region`` (``geometries``'), whose
    mask is Earth Engine's share of each square inside it: legacy clips every input
    to it, and the share weighs them in a sub-index."""
    popv, cdr = _ages(ids["worldpop"])
    return _export(
        {
            "lcz": _lcz(ids["lcz"]),
            "popv": popv,
            "cdr": cdr,
            "shdi": ee.Image(ASSETS["shdi"]),
            "imr": ee.Image(ASSETS["imr"]),
            "region": ee.Image.constant(1).clip(region),
        },
        grids,
        dest,
    )


def water(g: Geometries) -> dict[str, Any]:
    """``legacy:976-981``: the coastline polygons over the simplified region, as
    GeoJSON, in one request."""
    found = ee.FeatureCollection(ASSETS["coastlines"]).filterBounds(g.simplified)
    return dict(earth_engine_client.info(found))


def ranges(
    window: tuple[str, str],
    g: Geometries,
    ids: dict[str, list[str]],
    scale_m: float,
) -> dict[str, tuple[float, float] | None]:
    """``legacy:1676-1923``: each input's smallest and largest value over the
    simplified region at ``scale_m``, each clipped to the region first, in one
    request; albedo after legacy's inversion and NDVI after its sign flip, so the
    pair is in scoring space. ``None`` for an input with no pixel or one value.
    Population is not here: it is the project's, ranged locally.

    Legacy reduces each band alone; all here are composites, whose default
    projection is the same, so one multi-band reduction reads the same pixels."""
    from ghsci.imagery.legacy_heat_index import scorable

    lst, albedo = _means("landsat", window, g, ids)
    ndvi, ndbi = _means("sentinel2", window, g, ids)
    popv, _ = _ages(ids["worldpop"])
    images = {
        "lst": lst,
        "lsa": ee.Image(1).subtract(albedo),
        "ndvi": ndvi.multiply(-1),
        "ndbi": ndbi,
        "lcz": _lcz(ids["lcz"]),
        "popv": popv,
    }
    stack = ee.Image.cat(
        [image.clip(g.region).rename(key) for key, image in images.items()]
    )
    found = earth_engine_client.info(
        stack.reduceRegion(
            reducer=ee.Reducer.minMax(), geometry=g.simplified, scale=scale_m
        )
    )
    return {
        key: scorable(found.get(f"{key}_min"), found.get(f"{key}_max"))
        for key in images
    }


__all__ = [
    "ASSETS",
    "BANDS",
    "COLLECTIONS",
    "LCZ",
    "WORLDPOP",
    "asset_versions",
    "collection_ids",
    "inputs",
    "ranges",
    "water",
    "Geometries",
    "RECIPE_VERSION",
    "SENSORS",
    "build",
    "geometries",
    "held",
    "monthly_day_max",
    "scene_ids",
]
