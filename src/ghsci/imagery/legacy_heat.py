"""Legacy's satellite inputs of the heat index without Earth Engine (ADR 0019;
heat's ``legacy_open`` route).

Legacy computes them inside Earth Engine (``global-indicators`` branch ``earth-engine``
@ ``9bdbad12``), defects included, and this module reproduces each as Earth Engine
evaluates it (``ghsci.imagery.ee_emulation``). It is a port of the parity study's
replica (``lf_guhvi_x.py``, its primary arm), which matched legacy's seven reference
runs.

- **Grids.** Legacy evaluates on two: 1 km cells on multiples of 1 km in the project's
  CRS, over the buffered region, which its tables hold; and a lattice of a thousandth of
  an equatorial degree-kilometre in EPSG:4326, over the region, which sets each input's
  range and the quintiles.
- **Landsat.** Landsat 8 only. The thermal band is the mean of each block's valid
  pixels, in °C. ``QA_PIXEL`` and ``QA_RADSAT`` are sampled at a block's top-left pixel:
  a block counts where that pixel shows no fill, dilated cloud, cirrus, cloud or shadow
  and no saturated band. Water is not masked. Albedo is Liang's formula with legacy's
  constant, ten times the published one, masked by the cloud bit alone. Legacy computes
  it on top-of-atmosphere reflectance (``T1_TOA``): from USGS's Level-1 files when the
  deployment has a USGS account (``ghsci.imagery.usgs``), each band's mean scaled by the
  scene's coefficients and the sine of its sun elevation, as Earth Engine does; without
  one, surface reflectance stands in.
- **Sentinel-2.** Red, near infrared and short-wave infrared are the mean of each
  block's valid pixels, of reflectance clamped at 0; ``QA60`` is sampled at the top-left
  pixel of its own block, and a block counts where it flags neither cloud nor cirrus.
  NDVI and NDBI are computed from the blocks' means. A scene with no mask file is left
  out.

Every band is read on the scene's own pixels, block by block through the image block
store (``ghsci.imagery.read``). Sentinel-2's are read from the 40 m average each file
keeps, a sixteenth of the pixels, where the study's replica read 10 m. Every level
legacy read is a whole number of 40 m pixels from the tile's corner, so a block is the
same block. Two things differ, both small: a block's 40 m pixels weigh the same whatever
their share of valid 10 m pixels (it matters at a swath's edge), and reflectance is
clamped after the 40 m average, not before.
"""

from __future__ import annotations

import concurrent.futures as cf
import functools
import math
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import numpy.typing as npt
from rasterio.windows import Window

from ghsci.imagery import landsat, planetary
from ghsci.imagery.composite import normalised_difference, reflectance
from ghsci.imagery.ee_emulation import (
    QA60_CLOUD,
    QA60_M,
    Layer,
    Points,
    block_reduce,
    collection_mean,
    in_memory,
    pyramid_factor,
    qa60,
)
from ghsci.imagery.grid import Grid
from ghsci.imagery.layers import Layer as LayerFile
from ghsci.imagery.read import read_window
from ghsci.imagery.sentinel2 import MAX_READS, readers, stored_level
from ghsci.imagery.stac import item_crs
from ghsci.spatial.geo import reproject

if TYPE_CHECKING:
    from ghsci.caching import Cache

#: One pixel of legacy's lattice: 1 km of an equatorial degree.
DEGREE_KM = 1000 / 111319.49079327357
#: Legacy's grid: 1 km, or 100 m for a region under ``MIN_AREA_KM2`` (``legacy:871-890``).
_CELL_M = 1000.0
_FINE_CELL_M = 100.0

#: The only platform legacy reads.
LANDSAT_PLATFORM = "landsat-8"
#: ``QA_PIXEL`` bits 0 to 4: fill, dilated cloud, cirrus, cloud, cloud shadow.
_LST_NOT_CLEAR = 0b1_1111
_CLOUD_BIT = 3
_FILL = 1
#: Legacy's constant in Liang's formula; the published one is -0.0018.
_ALBEDO_CONSTANT = -0.018

#: The level Sentinel-2's bands are read at: the coarsest each file keeps as a true
#: average of its pixels (Earth Search), and a divisor of every level legacy read.
_STORED_M = 40.0
#: Threads for the Level-1 scenes, whose links USGS gives one scene at a time (about
#: 5 s each): enough that reading a scene's files never makes the next request wait.
#: Chosen, not tuned.
_LINK_BOUND_READS = 8
#: Marks a 40 m pixel with no valid pixel under it; reflectance is never negative.
_NO_VALUE = -1.0


#: The range the method was measured in (the parity study's seven cities, 2025).
MIN_AREA_KM2 = 25.0
NORTHERNMOST_DEG = 59.6
FIRST_YEAR = 2025
_ZONE_TILE_DEG = 60


def unmeasured(region: Any, area_km2: float, year: int) -> str | None:
    """Why nobody measured this method for ``region`` (EPSG:4326), its area and the
    ``year``, as a sentence; ``None`` when it is inside what the study covered. A year
    after the study's is not refused: the run says it was not checked."""
    west, _, east, north = region.bounds
    if area_km2 < MIN_AREA_KM2:
        case = "a region under 25 km², where legacy works on a 100 m grid"
    elif north > NORTHERNMOST_DEG:
        case = "a region north of 59.6° N, past the northernmost reference city"
    elif year < FIRST_YEAR:
        case = "a year before 2025"
    elif math.floor(west / _ZONE_TILE_DEG) != math.floor(east / _ZONE_TILE_DEG):
        case = (
            "a region across a multiple of 60° of longitude, where two tiles of the "
            "climate zone map meet"
        )
    else:
        return None
    return (
        f"The legacy replica of the heat index was not measured for {case}. "
        "Use the reviewed method there."
    )


def _centres(
    bounds: tuple[float, float, float, float], res: float
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """The centres of the pixels of ``res`` on multiples of ``res`` that cover
    ``bounds``, north first."""
    west, south, east, north = bounds
    x = np.arange(np.floor(west / res), np.ceil(east / res)) * res + res / 2
    y = np.arange(np.ceil(north / res), np.floor(south / res), -1) * res - res / 2
    return np.meshgrid(x, y)


def scale_m(region_metric: Any) -> float:
    """Legacy's grid side for ``region_metric`` (in the project's metric CRS, whose
    planar area legacy measures): 100 m under ``MIN_AREA_KM2``, else 1 km."""
    return _FINE_CELL_M if region_metric.area / 1e6 < MIN_AREA_KM2 else _CELL_M


def grids(
    region: Any, buffer: Any, crs: str, scale_m: float = _CELL_M
) -> dict[str, Points]:
    """Legacy's two output grids for a ``region`` and its ``buffer`` (both in ``crs``,
    the project's metric CRS): ``cells``, squares of ``scale_m`` on its multiples, and
    ``lattice``, Earth Engine's default grid at that scale (``scale_m`` of an
    equatorial degree)."""
    step = DEGREE_KM * scale_m / _CELL_M
    west, south, east, north = reproject(
        region, src_crs=crs, dst_crs="EPSG:4326"
    ).bounds
    around = (west - step, south - step, east + step, north + step)
    return {
        "cells": Points(*_centres(buffer.bounds, scale_m), crs, scale_m),
        "lattice": Points(*_centres(around, step), "EPSG:4326", step),
    }


def raster_grid(points: Points) -> Grid:
    """The raster grid whose pixel centres are ``points``."""
    half = points.res / 2
    return Grid(
        crs=points.crs,
        west=float(points.x[0, 0] - half),
        north=float(points.y[0, 0] + half),
        res=points.res,
        width=points.x.shape[1],
        height=points.x.shape[0],
    )


def _has_value(dn: npt.NDArray[Any]) -> npt.NDArray[np.bool_]:
    return np.asarray(dn > 0)


def _nothing(points: Points) -> Layer:
    """A layer with no value at any of ``points``."""
    return np.full(points.x.shape, np.nan), np.zeros(points.x.shape)


def _href(item: dict[str, Any], asset: str) -> str:
    """The link to read ``asset`` from: Planetary Computer's signed, USGS's as given."""
    href = str(item["assets"][asset]["href"])
    return planetary.signed(href) if ".blob.core.windows.net/" in href else href


def _levels(
    item: dict[str, Any], points: Points, blocks: Cache | None
) -> Callable[[str, Literal["mean", "sample"], Any], Layer]:
    """A reader of a Landsat scene's files at the level Earth Engine reads for
    ``points``."""
    crs, west, north, height, width = landsat.lattice(item)
    factor = pyramid_factor(landsat.RES_M, max(height, width), crs, points)

    def level(asset: str, how: Literal["mean", "sample"], valid: Any) -> Layer:
        href = _href(item, asset)
        return block_reduce(
            lambda window: read_window(href, window, blocks=blocks),
            (west, north),
            landsat.RES_M,
            crs,
            factor,
            points,
            how=how,
            valid=valid,
        )

    return level


def _landsat_on(
    item: dict[str, Any], points: Points, blocks: Cache | None, with_albedo: bool
) -> tuple[Layer, Layer]:
    """A Landsat scene's temperature and albedo at ``points``; without
    ``with_albedo``, no albedo, and its five bands stay unread."""
    level = _levels(item, points, blocks)
    quality, sampled = level("qa_pixel", "sample", lambda dn: dn != _FILL)
    saturated, _ = level("qa_radsat", "sample", lambda dn: np.ones(dn.shape, bool))
    bits = np.nan_to_num(quality).astype(np.int64)
    clear = (
        (sampled > 0) & (bits & _LST_NOT_CLEAR == 0) & (np.nan_to_num(saturated) == 0)
    )
    no_cloud = (sampled > 0) & (bits >> _CLOUD_BIT & 1 == 0)
    # a clear block has no cloud: with neither, the bands stay unread
    if not (no_cloud if with_albedo else clear).any():
        return _nothing(points), _nothing(points)
    thermal, seen = level("lwir11", "mean", _has_value)
    lst = thermal * landsat.ST_SCALE + landsat.ST_OFFSET - landsat.KELVIN
    if not with_albedo:
        return (lst, seen * clear), _nothing(points)
    bands = {
        asset: level(asset, "mean", _has_value) for asset in landsat.ALBEDO_WEIGHTS
    }
    weighted = np.sum(
        [
            weight * (bands[asset][0] * landsat.SR_SCALE + landsat.SR_OFFSET)
            for asset, weight in landsat.ALBEDO_WEIGHTS.items()
        ],
        axis=0,
    )
    albedo = (weighted + _ALBEDO_CONSTANT) / landsat.ALBEDO_DIVISOR
    in_every_band = np.minimum.reduce([band[1] for band in bands.values()])
    return (lst, seen * clear), (albedo, in_every_band * no_cloud)


def landsat_scene(
    item: dict[str, Any],
    grids: dict[str, Points],
    *,
    blocks: Cache | None = None,
    with_albedo: bool = True,
) -> dict[str, dict[str, Layer]]:
    """A Landsat scene's land surface temperature (°C) and albedo on each of ``grids``,
    as ``{"lst": {grid: layer}, "albedo": {grid: layer}}``. Without ``with_albedo`` (a
    season whose albedo comes from Level-1 scenes) albedo has no value."""
    found = {
        name: _landsat_on(item, points, blocks, with_albedo)
        for name, points in grids.items()
    }
    return {
        "lst": {name: layers[0] for name, layers in found.items()},
        "albedo": {name: layers[1] for name, layers in found.items()},
    }


def _toa_on(item: dict[str, Any], points: Points, blocks: Cache | None) -> Layer:
    """A Level-1 scene's albedo on top-of-atmosphere reflectance at ``points``."""
    level = _levels(item, points, blocks)
    quality, sampled = level("qa_pixel", "sample", lambda dn: dn != _FILL)
    bits = np.nan_to_num(quality).astype(np.int64)
    no_cloud = (sampled > 0) & (bits >> _CLOUD_BIT & 1 == 0)
    if not no_cloud.any():  # the five bands stay unread
        return _nothing(points)
    sun = math.sin(math.radians(float(item["properties"]["sun_elevation"])))
    coefficients = item["properties"]["toa"]
    bands = {
        asset: level(asset, "mean", _has_value) for asset in landsat.ALBEDO_WEIGHTS
    }
    weighted = np.sum(
        [
            weight
            * (coefficients[asset][0] * bands[asset][0] + coefficients[asset][1])
            / sun
            for asset, weight in landsat.ALBEDO_WEIGHTS.items()
        ],
        axis=0,
    )
    albedo = (weighted + _ALBEDO_CONSTANT) / landsat.ALBEDO_DIVISOR
    in_every_band = np.minimum.reduce([band[1] for band in bands.values()])
    return albedo, in_every_band * no_cloud


def toa_scene(
    item: dict[str, Any], grids: dict[str, Points], *, blocks: Cache | None = None
) -> dict[str, dict[str, Layer]]:
    """A Level-1 scene's albedo on each of ``grids``, as ``{"albedo": {grid: layer}}``.
    The item carries ``toa`` (per band, multiplier and offset) and ``sun_elevation``
    (``usgs.Session.resolve``)."""
    return {
        "albedo": {
            name: _toa_on(item, points, blocks) for name, points in grids.items()
        }
    }


def _sentinel2_on(
    item: dict[str, Any],
    flags: npt.NDArray[np.int32],
    points: Points,
    blocks: Cache | None,
) -> tuple[Layer, Layer]:
    """A Sentinel-2 scene's NDVI and NDBI at ``points``, masked by ``flags``."""
    crs = item_crs(item)
    red = item["assets"]["red"]
    west, north = float(red["proj:transform"][2]), float(red["proj:transform"][5])
    size = max(red["proj:shape"])

    def band(asset: str) -> Layer:
        native = float(item["assets"][asset]["proj:transform"][0])
        factor = pyramid_factor(native, round(size * 10 / native), crs, points)
        stored = factor * native / _STORED_M
        if stored < 1 or stored % 1:
            raise ValueError(
                f"{item['id']}: {asset} would be read at {factor * native:g} m, and the "
                f"replica reads whole blocks of the stored {_STORED_M:g} m level"
            )
        href = item["assets"][asset]["href"]
        level = stored_level(item, asset, _STORED_M)

        def read(window: Window) -> npt.NDArray[np.float64]:
            dn = read_window(href, window, level=level, blocks=blocks)
            clamped = np.maximum(reflectance(item, asset, dn.astype(np.float64)), 0.0)
            return np.where(dn > 0, clamped, _NO_VALUE)

        return block_reduce(
            read,
            (west, north),
            _STORED_M,
            crs,
            round(stored),
            points,
            how="mean",
            valid=lambda values: values >= 0,
        )

    sampled, _ = block_reduce(
        in_memory(flags),
        (west, north),
        float(QA60_M),
        crs,
        pyramid_factor(QA60_M, round(size * 10 / QA60_M), crs, points),
        points,
        how="sample",
        valid=lambda values: np.ones(values.shape, bool),
    )
    clear = np.round(np.nan_to_num(sampled)).astype(np.int64) & QA60_CLOUD == 0
    if not clear.any():  # every point is under cloud: the three bands stay unread
        return _nothing(points), _nothing(points)
    (b4, in_red), (b8, in_nir), (b11, in_swir) = (
        band("red"),
        band("nir"),
        band("swir16"),
    )
    return (
        (normalised_difference(b8, b4), np.minimum(in_red, in_nir) * clear),
        (normalised_difference(b11, b8), np.minimum(in_swir, in_nir) * clear),
    )


def sentinel2_scene(
    item: dict[str, Any], grids: dict[str, Points], *, blocks: Cache | None = None
) -> dict[str, dict[str, Layer]] | None:
    """A Sentinel-2 scene's NDVI and NDBI on each of ``grids``, as
    ``{"ndvi": {grid: layer}, "ndbi": {grid: layer}}``; ``None`` for a scene with no
    cloud-mask file, which legacy cannot mask and so does not hold."""
    flags = qa60(item, blocks=blocks)
    if flags is None:
        return None
    found = {
        name: _sentinel2_on(item, flags, points, blocks)
        for name, points in grids.items()
    }
    return {
        "ndvi": {name: layers[0] for name, layers in found.items()},
        "ndbi": {name: layers[1] for name, layers in found.items()},
    }


def _by_id(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(items, key=lambda item: str(item["id"]))


def _read(
    scene: Callable[..., Any],
    items: list[dict[str, Any]],
    grids: dict[str, Points],
    *,
    threads: int,
    blocks: Cache | None,
    check: Callable[[], None] | None,
    resolve: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> list[Any]:
    """``scene`` of every item, on ``threads`` at once, in the items' order."""

    def one(item: dict[str, Any]) -> Any:
        if check is not None:
            check()
        if resolve is not None:
            item = resolve(item)
        return scene(item, grids, blocks=blocks)

    with cf.ThreadPoolExecutor(max(1, threads)) as pool:
        return list(pool.map(one, items))


def _season(
    found: list[dict[str, dict[str, Layer]]], layer: str, grids: dict[str, Points]
) -> dict[str, Layer]:
    if not found:
        return {name: _nothing(points) for name, points in grids.items()}
    return {
        name: collection_mean([scene[layer][name] for scene in found]) for name in grids
    }


def landsat_season(
    items: list[dict[str, Any]],
    grids: dict[str, Points],
    *,
    blocks: Cache | None = None,
    reads: int = MAX_READS,
    check: Callable[[], None] | None = None,
    toa_items: list[dict[str, Any]] | None = None,
    resolve: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Layer]], dict[str, Any]]:
    """A hot season's ``lst`` and ``albedo`` on each of ``grids``, each the collection
    mean of its scenes (Landsat 8 alone, as legacy), and which scenes they came from.
    With no scene, no value anywhere.

    Given ``toa_items`` (Level-1 scenes), albedo is their top-of-atmosphere albedo, and
    not the Level-2 scenes' stand-in. ``resolve`` turns an item into one with its
    files' links just before it is read (``usgs.Session.resolve``).

    ``reads`` scenes are read at once, and reduced in the order of their ids, so the
    layers do not depend on the threads. ``check`` is called before each scene, to stop
    between two (``raise_if_aborted``).
    """
    # no more threads than the process may hold files open for
    threads = min(reads, readers())
    thermal = _by_id(
        [i for i in items if i["properties"].get("platform") == LANDSAT_PLATFORM]
    )
    reflected = _by_id(toa_items or [])
    read = functools.partial(
        _read, grids=grids, blocks=blocks, check=check, resolve=resolve
    )
    # Level-1 scenes wait on USGS's links, one scene at a time: their reads run on a few
    # threads of their own, beside the others, within the files the process may hold
    side = min(_LINK_BOUND_READS, readers() - threads)
    with cf.ThreadPoolExecutor(1) as beside:
        toa_layers = (
            None
            if toa_items is None
            else beside.submit(read, toa_scene, reflected, threads=side)
        )
        landsat_layers = read(
            functools.partial(landsat_scene, with_albedo=toa_items is None),
            thermal,
            threads=threads,
        )
        albedo_layers = landsat_layers if toa_layers is None else toa_layers.result()
    found: dict[str, Any] = {"landsat_scene_ids": [str(i["id"]) for i in thermal]}
    if toa_items is not None:
        found["landsat_toa_scene_ids"] = [str(i["id"]) for i in reflected]
    return (
        {
            "lst": _season(landsat_layers, "lst", grids),
            "albedo": _season(albedo_layers, "albedo", grids),
        },
        found,
    )


def sentinel2_season(
    items: list[dict[str, Any]],
    grids: dict[str, Points],
    *,
    blocks: Cache | None = None,
    reads: int = MAX_READS,
    check: Callable[[], None] | None = None,
) -> tuple[dict[str, dict[str, Layer]], dict[str, Any]]:
    """A hot season's ``ndvi`` and ``ndbi`` on each of ``grids``, as
    :func:`landsat_season` makes ``lst``; a scene whose cloud mask is missing is left
    out and named."""
    optical = _by_id(items)
    read_optical = _read(
        sentinel2_scene,
        optical,
        grids,
        threads=min(reads, readers()),
        blocks=blocks,
        check=check,
    )
    masked = [layers for layers in read_optical if layers is not None]
    found = {
        "sentinel2_scene_ids": [str(item["id"]) for item in optical],
        "sentinel2_scenes_without_mask": [
            str(item["id"])
            for item, layers in zip(optical, read_optical, strict=True)
            if layers is None
        ],
    }
    return (
        {
            "ndvi": _season(masked, "ndvi", grids),
            "ndbi": _season(masked, "ndbi", grids),
        },
        found,
    )


def imagery(
    landsat_items: list[dict[str, Any]],
    sentinel2_items: list[dict[str, Any]],
    grids: dict[str, Points],
    *,
    blocks: Cache | None = None,
    reads: int = MAX_READS,
    check: Callable[[], None] | None = None,
    toa_items: list[dict[str, Any]] | None = None,
    resolve: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, Layer]], dict[str, Any]]:
    """Both seasons, :func:`landsat_season` then :func:`sentinel2_season`: the four
    layers and which scenes they came from."""
    thermal, thermal_found = landsat_season(
        landsat_items,
        grids,
        blocks=blocks,
        reads=reads,
        check=check,
        toa_items=toa_items,
        resolve=resolve,
    )
    optical, optical_found = sentinel2_season(
        sentinel2_items, grids, blocks=blocks, reads=reads, check=check
    )
    found = thermal_found | optical_found
    if toa_items is not None:  # the key order of the one-call season
        found["landsat_toa_scene_ids"] = found.pop("landsat_toa_scene_ids")
    return thermal | optical, found


def write_grids(
    layers: dict[str, dict[str, Layer]], grids: dict[str, Points], dest: Path
) -> list[str]:
    """``layers`` as one GeoTIFF per grid in ``dest`` (``cells.tif``,
    ``lattice.tif``): each layer's values, NaN where there is none, then its mask, as
    float64 bands. Returns the bands' names, in file order."""
    import rasterio

    bands = [band for key in layers for band in (key, f"{key}_mask")]
    for name, points in grids.items():
        grid = raster_grid(points)
        with rasterio.open(
            dest / f"{name}.tif", "w", **grid.profile(len(bands), "float64", None)
        ) as out:
            for index, key in enumerate(layers):
                values, mask = layers[key][name]
                out.write(values, 2 * index + 1)
                out.write(mask, 2 * index + 2)
    return bands


def read_grids(
    layer: LayerFile, grids: tuple[str, ...] = ("cells", "lattice")
) -> dict[str, dict[str, Layer]]:
    """What :func:`write_grids` wrote, back from the stored ``layer``."""
    return read_files(list(layer.meta["bands"]), {n: layer.file(n) for n in grids})


def read_files(bands: list[str], files: dict[str, Path]) -> dict[str, dict[str, Layer]]:
    """What :func:`write_grids` wrote as ``bands``, from each grid's file."""
    import rasterio

    keys = [band for band in bands if not band.endswith("_mask")]
    found: dict[str, dict[str, Layer]] = {key: {} for key in keys}
    for name, path in files.items():
        with rasterio.open(path) as src:
            for key in keys:
                found[key][name] = (
                    src.read(bands.index(key) + 1).astype(np.float64),
                    src.read(bands.index(f"{key}_mask") + 1).astype(np.float64),
                )
    return found


__all__ = [
    "DEGREE_KM",
    "FIRST_YEAR",
    "LANDSAT_PLATFORM",
    "grids",
    "imagery",
    "landsat_season",
    "read_files",
    "read_grids",
    "sentinel2_season",
    "write_grids",
    "raster_grid",
    "scale_m",
    "unmeasured",
    "landsat_scene",
    "sentinel2_scene",
    "toa_scene",
]
