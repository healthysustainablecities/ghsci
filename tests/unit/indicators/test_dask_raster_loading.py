from __future__ import annotations

import os
import numpy as np
import xarray as xr
import rasterio
from rasterio.transform import from_origin
import tempfile

from ghsci.spatial.datasources.loaders import load_raster


def _create_temp_geotiff(tmpdir, width=128, height=128, dtype=rasterio.uint16):
    path = os.path.join(tmpdir, 'test.tif')
    transform = from_origin(0, height, 1, 1)
    data = (np.random.rand(height, width) * 1000).astype(dtype)
    profile = {
        'driver': 'GTiff',
        'height': height,
        'width': width,
        'count': 1,
        'dtype': dtype,
        'crs': 'EPSG:4326',
        'transform': transform,
    }
    with rasterio.open(path, 'w', **profile) as dst:
        dst.write(data, 1)
    return path


def test_load_raster_with_dask_chunks(tmp_path):
    tif = _create_temp_geotiff(tmp_path)
    da = load_raster(str(tif), use_dask=True, chunks={"x": 64, "y": 64})
    # Dask-backed arrays have a .chunks attribute on the data
    assert hasattr(da.data, 'chunks')
    # Clip and reproject paths still work
    da2 = load_raster(str(tif), bounds=(0, 0, 64, 64), crs='EPSG:3857', use_dask=True)
    assert da2.rio.crs is not None


