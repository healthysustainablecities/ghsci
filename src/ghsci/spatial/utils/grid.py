"""Spatial unit creation utilities (moved from indicators).

- Vector units from polygons
- Raster units from bounds/layers
- Grid units
"""

from __future__ import annotations

import logging
from math import cos, radians
from typing import Optional, Tuple

import geopandas as gpd
import numpy as np
import xarray as xr
from pyproj import CRS
from shapely.geometry import Polygon
from shapely.geometry import box as shapely_box

logger = logging.getLogger(__name__)


def _is_geographic(crs: str | CRS | None) -> bool:
    if crs is None:
        return False
    try:
        c = CRS.from_user_input(crs)
        return c.is_geographic
    except Exception:
        return False


def create_vector_units(
    polygons: gpd.GeoDataFrame,
    unit_id_column: str = "unit_id",
    crs: str = "EPSG:4326",
) -> gpd.GeoDataFrame:
    if len(polygons) == 0:
        raise ValueError("Polygons GeoDataFrame is empty")
    if "geometry" not in polygons.columns:
        raise ValueError("Polygons must have 'geometry' column")
    if unit_id_column not in polygons.columns:
        polygons = polygons.copy()
        polygons[unit_id_column] = [f"unit_{i}" for i in range(len(polygons))]
    current_crs = polygons.crs
    if current_crs and str(current_crs) != str(crs):
        polygons = polygons.to_crs(crs)
    logger.info("Created %d vector units", len(polygons))
    return polygons


def create_raster_units(
    bounds: Tuple[float, float, float, float],
    resolution: float,
    crs: str = "EPSG:4326",
    fill_value: float = 0.0,
    origin: str = "corner",
) -> xr.DataArray:
    if len(bounds) != 4:
        raise ValueError("bounds must be a tuple of 4 values")
    if resolution <= 0:
        raise ValueError("resolution must be positive")
    xmin, ymin, xmax, ymax = bounds
    if xmin >= xmax or ymin >= ymax:
        raise ValueError("Invalid bounds")

    is_geo = _is_geographic(crs)
    if is_geo:
        lat_mid = (ymin + ymax) / 2.0
        deg_per_meter_y = 1.0 / 110_574.0
        deg_per_meter_x = 1.0 / (111_320.0 * max(cos(radians(lat_mid)), 1e-6))
        x_step = resolution * deg_per_meter_x
        y_step = resolution * deg_per_meter_y
        logger.info(
            "Using geographic CRS; steps ~ %.8f° lon, %.8f° lat at φ≈%.4f",
            x_step,
            y_step,
            lat_mid,
        )
    else:
        x_step = float(resolution)
        y_step = float(resolution)
        logger.info("Using projected CRS; steps = %s m", x_step)

    num_x = int(np.floor((xmax - xmin) / x_step))
    num_y = int(np.floor((ymax - ymin) / y_step))
    if num_x <= 0 or num_y <= 0:
        raise ValueError(
            "Bounds too small for the chosen resolution to form at least one cell"
        )

    if origin == "corner":
        x_coords = xmin + np.arange(num_x) * x_step
        y_coords = ymin + np.arange(num_y) * y_step
    elif origin == "center":
        x_coords = xmin + (x_step / 2.0) + np.arange(num_x) * x_step
        y_coords = ymin + (y_step / 2.0) + np.arange(num_y) * y_step
    else:
        raise ValueError("origin must be 'corner' or 'center'")

    raster = xr.DataArray(
        np.full((len(y_coords), len(x_coords)), fill_value),
        coords={"y": y_coords, "x": x_coords},
        dims=["y", "x"],
        attrs={
            "origin": origin,
            "x_step": x_step,
            "y_step": y_step,
            "bounds": (xmin, ymin, xmax, ymax),
            "crs": str(crs),
        },
    )

    try:
        import rioxarray  # noqa: F401

        raster = raster.rio.write_crs(crs, inplace=False)
        try:
            from rasterio.transform import from_bounds

            transform = from_bounds(
                xmin, ymin, xmax, ymax, raster.sizes["x"], raster.sizes["y"]
            )
            raster = raster.rio.write_transform(transform, inplace=False)
        except Exception:
            logger.debug("rasterio not available; transform not written")
    except Exception:
        logger.debug("rioxarray not available; relying on attrs only")

    logger.info("Created raster with shape %s", raster.shape)
    return raster


def raster_from_layer(
    layer: gpd.GeoDataFrame,
    resolution: float,
    fill_value: float = 0.0,
    origin: str = "corner",
) -> xr.DataArray:
    if len(layer) == 0:
        raise ValueError("Layer is empty")
    bounds = layer.total_bounds
    layer_crs = layer.crs or "EPSG:4326"
    return create_raster_units(
        tuple(bounds), resolution, str(layer_crs), fill_value, origin=origin
    )


def raster_to_vector_units(raster: xr.DataArray) -> gpd.GeoDataFrame:
    """Convert raster to vector polygons using optimized pixel-level vectorization."""

    from rasterio.transform import xy
    from shapely import polygons

    if raster.size == 0:
        raise ValueError("Raster is empty")

    data_array = raster.data
    transform = raster.attrs["transform"]
    crs = raster.attrs["crs"]
    mask = ~np.isnan(data_array)
    rows, cols = np.where(mask)
    ulx, uly = xy(transform, rows, cols, offset="ul")
    lrx, lry = xy(transform, rows, cols, offset="lr")
    ulx = np.asarray(ulx)
    uly = np.asarray(uly)
    lrx = np.asarray(lrx)
    lry = np.asarray(lry)
    xs = np.stack([ulx, lrx, lrx, ulx, ulx], axis=1)
    ys = np.stack([uly, uly, lry, lry, uly], axis=1)
    coords = np.stack([xs, ys], axis=-1)
    geoms = polygons(coords)
    values = data_array[rows, cols]
    gdf_notebook = gpd.GeoDataFrame({"value": values}, geometry=geoms, crs=crs)

    return gdf_notebook


def create_grid_units(
    bounds: Tuple[float, float, float, float],
    resolution: float,
    crs: str = "EPSG:4326",
) -> gpd.GeoDataFrame:
    if len(bounds) != 4:
        raise ValueError("bounds must be a tuple of 4 values")
    if resolution <= 0:
        raise ValueError("resolution must be positive")
    xmin, ymin, xmax, ymax = bounds
    if xmin >= xmax or ymin >= ymax:
        raise ValueError("Invalid bounds")

    # Warn for geographic CRS: resolution interpreted as degrees
    if _is_geographic(crs):
        logger.warning(
            "create_grid_units: CRS is geographic; resolution is interpreted in degrees"
        )

    x_coords = np.arange(xmin, xmax, resolution)
    y_coords = np.arange(ymin, ymax, resolution)

    # Vectorized grid creation
    xx, yy = np.meshgrid(x_coords, y_coords)
    x_flat = xx.ravel()
    y_flat = yy.ravel()

    # Create boxes using vectorized operations
    boxes = [
        shapely_box(x, y, x + resolution, y + resolution)
        for x, y in zip(x_flat, y_flat)
    ]

    # Create indices for grid cells
    y_indices, x_indices = np.meshgrid(
        range(len(y_coords)), range(len(x_coords)), indexing="ij"
    )
    ids = [f"cell_{i}_{j}" for i, j in zip(y_indices.ravel(), x_indices.ravel())]

    # Create GeoDataFrame with vectorized data
    gdf = gpd.GeoDataFrame(
        {
            "grid_id": ids,
            "geometry": boxes,
            "x": x_flat,
            "y": y_flat,
        },
        crs=crs,
    )
    logger.info("Created %d grid units", len(gdf))
    return gdf


def benchmark_grid_functions():
    """Benchmark function to test performance of grid creation functions.

    This function creates sample data and measures the time taken by each
    grid creation function. It's useful for verifying performance improvements
    and comparing different implementations.

    Returns:
        dict: A dictionary containing timing and count information for each function.
    """
    import time

    # Test bounds for benchmarking
    bounds = (0, 0, 1000, 1000)  # 1km x 1km area
    resolution = 100  # 100m resolution

    # Benchmark create_grid_units
    start_time = time.time()
    grid_units = create_grid_units(bounds, resolution)
    grid_time = time.time() - start_time

    # No H3 benchmark as H3 support has been removed
    h3_time = 0
    h3_units = []

    # Create a simple raster for testing raster_to_vector_units
    start_time = time.time()
    raster = create_raster_units(bounds, resolution)
    raster_creation_time = time.time() - start_time

    start_time = time.time()
    vector_units = raster_to_vector_units(raster)
    raster_to_vector_time = time.time() - start_time

    print(
        f"Grid units creation time: {grid_time:.4f} seconds ({len(grid_units)} units)"
    )
    print(f"Raster creation time: {raster_creation_time:.4f} seconds")
    print(
        f"Raster to vector conversion time: {raster_to_vector_time:.4f} seconds ({len(vector_units)} units)"
    )

    return {
        "grid_units_time": grid_time,
        "raster_creation_time": raster_creation_time,
        "raster_to_vector_time": raster_to_vector_time,
        "grid_units_count": len(grid_units),
        "vector_units_count": len(vector_units),
    }


__all__ = [
    "create_vector_units",
    "create_raster_units",
    "raster_from_layer",
    "raster_to_vector_units",
    "create_grid_units",
    "benchmark_grid_functions",  # Added for testing
]
