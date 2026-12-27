"""From a composite to the values of a project's features."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pandas as pd
import rasterio
from rasterio.io import MemoryFile

from ghsci.imagery.grid import Grid

#: A cell's overlap with a square thinner than this is rounding, not overlap: stored in
#: EPSG:4326, a cell comes back up to 1.3 mm off (EPSG:5635). Counted, it would decide a
#: cell wholly on a square with no value, because ``mode`` and a mean both go by the
#: squares that have one. A width, because a sliver's share of a square grows as squares
#: shrink. ponytail: goes in as a share of a square, so a real cell under ~3 m across
#: on a 1 km square reads as none; compare areas in metres if cells ever get that small.
_ROUNDING_M = 0.01

# Raster-sequential extraction retains statistics per geometry and band.
# Bound that working set independently of the size of the city's grid.
_HEAT_BATCH_SIZE = 8192


def zonal(
    source: Any,
    geometries: Sequence[Any],
    ops: Sequence[str],
    *,
    weights: Any = None,
    geometry_crs: str = "EPSG:4326",
    raster_sequential: bool = False,
) -> pd.DataFrame:
    """Exact-coverage statistics (exactextract ``ops``, named as it names them) of
    the raster ``source`` (a path or an open dataset) over ``geometries``, one row
    each, in input order. ``weights`` is an optional raster aligned to ``source``."""
    import geopandas as gpd
    from exactextract import exact_extract

    n = len(geometries)
    if n == 0:
        return pd.DataFrame()
    if isinstance(source, (str, Path)):
        with rasterio.open(source) as opened:
            return zonal(
                opened,
                geometries,
                ops,
                weights=weights,
                geometry_crs=geometry_crs,
                raster_sequential=raster_sequential,
            )
    frame: pd.DataFrame = exact_extract(
        source,
        gpd.GeoDataFrame(
            {"i": range(n)}, geometry=list(geometries), crs=geometry_crs
        ).to_crs(source.crs),
        list(ops),
        weights=weights,
        strategy="raster-sequential" if raster_sequential else "feature-sequential",
        include_cols=["i"],
        output="pandas",
    )
    if list(frame["i"]) != list(range(n)):
        raise AssertionError("exactextract returned geometries out of input order")
    return frame.drop(columns="i")


@contextmanager
def _band_stack(
    bands: npt.NDArray[np.floating], profile: dict[str, Any]
) -> Iterator[Any]:
    # no compression: read once and dropped, and over a city deflate is most of the cost
    stack_options = {"count": bands.shape[0], "nodata": np.nan, "compress": "none"}
    with MemoryFile() as memory:
        with memory.open(**profile | stack_options) as stack:
            stack.write(bands)
        with memory.open() as stack:
            yield stack


def band_means(
    bands: npt.NDArray[np.floating],
    profile: dict[str, Any],
    geometries: list[Any],
    *,
    op: str | Sequence[str] = "mean",
    geometry_crs: str = "EPSG:4326",
) -> npt.NDArray[np.float64]:
    """Per geometry (one row) and band (one column): the coverage-weighted mean of its
    valid pixels, or the exactextract ``op`` asked for, NaN with none. Several ``op``
    on one band: one column each, in order."""
    n, count = len(geometries), bands.shape[0]
    if n == 0:
        return np.zeros((0, count))
    with _band_stack(bands, profile) as stack:
        frame = zonal(
            stack,
            geometries,
            [op] if isinstance(op, str) else list(op),
            geometry_crs=geometry_crs,
        )
    return np.asarray(frame.to_numpy(float), np.float64)


def squares_to_cells(
    bands: npt.NDArray[np.floating],
    lattice: Grid,
    geometries: list[Any],
    *,
    op: str = "mean",
) -> npt.NDArray[np.float64]:
    """Per geometry (EPSG:4326, one row) and band on ``lattice`` (one column): ``op``
    over the squares it covers, NaN with none. Only for a coarse lattice whose squares
    can share a cell's edges: ``_ROUNDING_M``."""
    profile = lattice.profile(bands.shape[0], "float32", np.nan)
    width = f"min_coverage_frac={_ROUNDING_M / lattice.res}"
    values = np.empty((len(geometries), bands.shape[0]), dtype=np.float64)
    if not geometries:
        return values
    with _band_stack(bands, profile) as stack:
        for start in range(0, len(geometries), _HEAT_BATCH_SIZE):
            batch = slice(start, start + _HEAT_BATCH_SIZE)
            frame = zonal(
                stack, geometries[batch], [f"{op}({width})"], raster_sequential=True
            )
            values[batch] = frame.to_numpy(dtype=float)
    return values
