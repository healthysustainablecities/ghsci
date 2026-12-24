"""Legacy GHSCI's population grid, built inside ghsci (``aggregation.resample_m``).

Legacy GHSCI (``global-indicators`` main, ``ghsci.py`` ``raster_to_db`` and
``_utils.py`` ``reproject_raster``) never reads the population raster's own pixels:

1. it clips the raster to the bounds of the buffered study region, expressed in the
   raster's CRS, with ``gdal.Translate(projWin=...)``, which reads whole source
   pixels (``projwin_window``);
2. it reprojects the clip to the project CRS at a fixed cell size with
   ``calculate_default_transform(..., resolution=)`` and ``reproject(Resampling.sum)``;
3. it makes one cell per pixel of the result.

``resampled_source`` does steps 1 and 2 in memory, with the same rasterio calls, and
hands the result to the ``raster_pixels`` path, which does step 3 (and the rounding,
under ``round_value``). On legacy's Las Palmas 2025 example the lattice and the integer
populations equal legacy's on every cell.

GDAL's ``sum`` conserves the clip's total, but it weights each source pixel by an
approximate coverage fraction, so a cell's value blends several source pixels: an
approximation of area weighting, kept here because reproducing legacy needs it.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from ghsci.spatial.geo import transform_coords

if TYPE_CHECKING:
    from rasterio.windows import Window

    from ghsci.loaders.builtins.raster_grid import RasterGridLoaderParams


def projwin_window(bounds: tuple[float, float, float, float], transform: Any) -> Window:
    """The source pixels ``gdal.Translate(projWin=bounds)`` reads, for a north-up raster.

    GDAL (``apps/gdal_translate_lib.cpp``, nearest resampling, which aligns to input
    pixels) snaps the upper-left corner down to a whole pixel, then rounds the size up
    from that corner, each with a 0.001-pixel tolerance: an outward rounding that does
    not add a pixel for a bound within a thousandth of a pixel edge."""
    from rasterio.windows import Window

    min_x, min_y, max_x, max_y = bounds
    t = transform
    col_off = math.floor((min_x - t.c) / t.a + 0.001)
    row_off = math.floor((max_y - t.f) / t.e + 0.001)
    width = math.ceil((max_x - (col_off * t.a + t.c)) / t.a - 0.001)
    height = math.ceil((min_y - (row_off * t.e + t.f)) / t.e - 0.001)
    return Window(col_off, row_off, width, height)


@contextmanager
def resampled_source(
    params: RasterGridLoaderParams,
    acquisition_polygon_4326: Any,
    analysis_polygon_4326: Any,
) -> Iterator[tuple[RasterGridLoaderParams, dict[str, Any] | None]]:
    """``(params, audit)`` for the ``raster_pixels`` pass: unchanged without
    ``resample_m``; otherwise pointing at the resampled raster, held in memory for the
    duration of the block, with an audit of what was read and the totals."""
    if params.resample_m is None:
        yield params, None
        return

    import numpy as np
    import pyproj
    import rasterio
    from rasterio.io import MemoryFile
    from rasterio.warp import Resampling, calculate_default_transform, reproject
    from rasterio.windows import bounds as window_bounds

    from ghsci.loaders.builtins._raster_grid_core import require_raster_covers_region
    from ghsci.loaders.builtins._raster_preflight import validate_raster_source
    from ghsci.roi._geometry import resolve_metric_crs

    if params.source_path is None:
        raise ValueError("resample_m needs the source raster; source_path is unset")
    # Legacy resamples into the project CRS, where it also builds the buffer.
    dst_crs = resolve_metric_crs(analysis_polygon_4326, params.resample_crs)
    with rasterio.open(params.source_path) as src:
        validate_raster_source(
            src, band=params.band, source_path=str(params.source_path)
        )
        # The clip below is boundless: ground the raster does not have reads as
        # NoData, so the pixel pass can no longer tell that the region outruns it.
        require_raster_covers_region(src, analysis_polygon_4326, params)
        t = src.transform
        if (src.scales[params.band - 1], src.offsets[params.band - 1]) != (1.0, 0.0):
            raise ValueError(
                "resample_m sums stored pixel values, so the band must be unscaled; "
                f"band {params.band} has scale {src.scales[params.band - 1]} and "
                f"offset {src.offsets[params.band - 1]}."
            )
        to_src = pyproj.Transformer.from_crs("EPSG:4326", src.crs, always_xy=True)
        window = projwin_window(
            transform_coords(acquisition_polygon_4326, to_src.transform).bounds, t
        )
        nodata = params.nodata if params.nodata is not None else src.nodata
        # Pixels past the raster's edge read as NoData (or zero without one), as
        # gdal.Translate fills them.
        clip = src.read(
            params.band,
            window=window,
            boundless=True,
            fill_value=nodata if nodata is not None else 0,
        )
        clip_profile = {
            "driver": "GTiff",
            "dtype": clip.dtype,
            "count": 1,
            "crs": src.crs,
            "transform": src.window_transform(window),
            "width": int(window.width),
            "height": int(window.height),
            "nodata": nodata,
        }
        clip_bounds = window_bounds(window, t)

    def total(values: Any) -> float:
        valid = np.isfinite(values)
        if nodata is not None:
            valid &= values != nodata
        return float(values[valid].sum(dtype="float64"))

    with MemoryFile() as clip_file, MemoryFile() as out_file:
        with clip_file.open(**clip_profile) as dst:
            dst.write(clip, 1)
        with clip_file.open() as clipped:
            transform, width, height = calculate_default_transform(
                clipped.crs,
                dst_crs,
                clipped.width,
                clipped.height,
                *clipped.bounds,
                resolution=(params.resample_m, params.resample_m),
            )
            meta = clipped.meta | {
                "crs": dst_crs,
                "transform": transform,
                "width": width,
                "height": height,
            }
            with out_file.open(**meta) as out:
                reproject(
                    source=rasterio.band(clipped, 1),
                    destination=rasterio.band(out, 1),
                    src_transform=clipped.transform,
                    src_crs=clipped.crs,
                    dst_transform=transform,
                    dst_crs=dst_crs,
                    resampling=Resampling.sum,
                )
        with out_file.open() as out:
            resampled_total = total(out.read(1))
        audit = {
            "method": "sum",
            "crs": dst_crs,
            "cell_size_m": params.resample_m,
            # The clip read: its bounds in the source CRS, and as a window of the file.
            "source_bounds": list(clip_bounds),
            "source_window": [
                int(window.col_off),
                int(window.row_off),
                int(window.width),
                int(window.height),
            ],
            "transform": list(transform)[:6],
            "width": width,
            "height": height,
            "source_total": total(clip),
            "resampled_total": resampled_total,
        }
        yield params.model_copy(update={"source_path": out_file.name, "band": 1}), audit


__all__ = ["projwin_window", "resampled_source"]
