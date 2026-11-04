"""From a composite to the values of a project's features."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import rasterio
from rasterio.enums import Resampling
from rasterio.io import MemoryFile
from rasterio.warp import reproject

from ghsci.imagery.read import Grid


def band_means(
    bands: npt.NDArray[np.floating],
    profile: dict[str, Any],
    geometries: list[Any],
) -> npt.NDArray[np.float64]:
    """Per geometry (EPSG:4326, one row) and band (at least two, one column): the
    coverage-weighted mean of its valid pixels (exactextract), NaN with none."""
    import geopandas as gpd
    from exactextract import exact_extract

    n, count = len(geometries), bands.shape[0]
    if n == 0:
        return np.zeros((0, count))
    with MemoryFile() as memory:
        with memory.open(**profile | {"count": count, "nodata": np.nan}) as stack:
            stack.write(bands)
        with memory.open() as stack:
            frame = exact_extract(
                stack,
                gpd.GeoDataFrame(
                    {"i": range(n)}, geometry=geometries, crs="EPSG:4326"
                ).to_crs(profile["crs"]),
                ["mean"],
                include_cols=["i"],
                output="pandas",
            )
    if list(frame["i"]) != list(range(n)):
        raise AssertionError("exactextract returned geometries out of input order")
    columns = [f"band_{b + 1}_mean" for b in range(count)]
    return np.asarray(frame[columns].to_numpy(float), np.float64)


def block_means(
    composite: Path, layers: int, lattice: Grid
) -> list[npt.NDArray[np.float32]]:
    """Each of a composite's first ``layers`` bands averaged over the pixels of
    ``lattice``, a coarser grid, from its valid pixels."""
    out = []
    with rasterio.open(composite) as src:
        for band in range(1, layers + 1):
            block = np.full(lattice.shape, np.nan, np.float32)
            reproject(
                src.read(band),
                block,
                src_transform=src.transform,
                src_crs=src.crs,
                src_nodata=np.nan,
                dst_transform=lattice.transform,
                dst_crs=lattice.crs,
                dst_nodata=np.nan,
                resampling=Resampling.average,
            )
            out.append(block)
    return out
