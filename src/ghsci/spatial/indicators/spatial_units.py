"""Spatial units creation utilities."""

import logging
from math import cos, radians
from typing import Optional, Tuple

import geopandas as gpd
import numpy as np
import xarray as xr
from shapely.geometry import box as shapely_box

from ..utils.grid import _is_geographic
from ..utils.spatial_projections import get_crs
from .constants import DEFAULT_CRS

# Optional imports
try:
    import h3
except ImportError:
    h3 = None

logger = logging.getLogger(__name__)


def create_vector_units(
    polygons: gpd.GeoDataFrame,
    unit_id_column: str = "unit_id",
    crs: str = DEFAULT_CRS,
) -> gpd.GeoDataFrame:
    """Create vector units from polygons."""
    if len(polygons) == 0:
        raise ValueError("Polygons GeoDataFrame is empty")

    if "geometry" not in polygons.columns:
        raise ValueError("Polygons must have 'geometry' column")

    # Ensure unit_id_column exists
    if unit_id_column not in polygons.columns:
        polygons = polygons.copy()
        polygons[unit_id_column] = [f"unit_{i}" for i in range(len(polygons))]

    # Transform CRS if needed
    current_crs = get_crs(polygons)
    if current_crs and current_crs != crs:
        polygons = polygons.to_crs(crs)

    logger.info(f"Created {len(polygons)} vector units")
    return polygons


def create_raster_units(
    bounds: Tuple[float, float, float, float],
    resolution: float,
    crs: str = DEFAULT_CRS,
    fill_value: float = 0.0,
    origin: str = "corner",  # "corner" or "center"
) -> xr.DataArray:
    """Create raster units.

    - If CRS is geographic (e.g., EPSG:4326, EPSG:4269), use latitude-adjusted meters→degrees conversion
      so x/y steps differ by cos(latitude). This avoids a single 111km approximation.
    - Coordinates represent cell origins when origin="corner" (default), or centers when
      origin="center". Metadata about origin and step sizes is stored in attrs.
    """
    if len(bounds) != 4:
        raise ValueError("bounds must be a tuple of 4 values")

    if resolution <= 0:
        raise ValueError("resolution must be positive")

    xmin, ymin, xmax, ymax = bounds
    if xmin >= xmax or ymin >= ymax:
        raise ValueError("Invalid bounds")

    # Determine step sizes in CRS units
    # Geographic CRS (degrees) vs projected (meters)
    # Use existing utility function for proper CRS detection (handles all geographic CRS, not just EPSG:4326)
    is_geographic = _is_geographic(crs)

    if is_geographic:
        # Latitude-adjusted conversion (degrees per meter)
        lat_mid = (ymin + ymax) / 2.0
        # meters per degree latitude ~ 110_574; longitude ~ 111_320 * cos(lat)
        deg_per_meter_y = 1.0 / 110_574.0
        deg_per_meter_x = 1.0 / (111_320.0 * max(cos(radians(lat_mid)), 1e-6))
        x_step = resolution * deg_per_meter_x
        y_step = resolution * deg_per_meter_y
        logger.info(
            f"Using geographic CRS; steps ~ {x_step:.8f}° lon, {y_step:.8f}° lat at φ≈{lat_mid:.4f}"
        )
    else:
        x_step = float(resolution)
        y_step = float(resolution)
        logger.info(f"Using projected CRS; steps = {x_step} m")

    # Create coordinate arrays based on whole cells fully inside bounds
    # Number of cells along each axis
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

    # Create DataArray
    raster = xr.DataArray(
        np.full((len(y_coords), len(x_coords)), fill_value),
        coords={"y": y_coords, "x": x_coords},
        dims=["y", "x"],
        attrs={
            "origin": origin,
            "x_step": x_step,
            "y_step": y_step,
            "bounds": (xmin, ymin, xmax, ymax),
        },
    )

    # Attach rioxarray spatial metadata for interoperability (GeoTIFF, GDAL)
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
            # If rasterio not available, skip transform; coords still present
            pass
    except Exception:
        # rioxarray not available, keep attrs only
        raster.attrs["crs"] = crs

    logger.info(f"Created raster with shape {raster.shape}")
    return raster


def raster_from_layer(
    layer: gpd.GeoDataFrame,
    resolution: float,
    fill_value: float = 0.0,
    origin: str = "corner",
) -> xr.DataArray:
    """Create raster units matching a layer's bounds and CRS."""
    if len(layer) == 0:
        raise ValueError("Layer is empty")

    bounds = layer.total_bounds
    crs = get_crs(layer) or DEFAULT_CRS

    return create_raster_units(bounds, resolution, crs, fill_value, origin=origin)


def raster_to_vector_units(
    raster: xr.DataArray, unit_id_column: str = "unit_id"
) -> gpd.GeoDataFrame:
    """Convert raster to vector units."""
    if raster.size == 0:
        raise ValueError("Raster is empty")

    crs = raster.attrs.get("crs", DEFAULT_CRS)

    # Get raster dimensions and coordinate steps
    rows, cols = raster.shape
    x_coords = raster.x.values
    y_coords = raster.y.values

    # Calculate cell size more robustly
    if len(x_coords) > 1:
        x_step = float(raster.attrs.get("x_step", x_coords[1] - x_coords[0]))
    else:
        x_step = float(raster.attrs.get("x_step", 1.0))

    if len(y_coords) > 1:
        y_step = float(raster.attrs.get("y_step", y_coords[1] - y_coords[0]))
    else:
        y_step = float(raster.attrs.get("y_step", 1.0))

    origin = str(raster.attrs.get("origin", "corner"))

    # Safety guard for very large rasters (advise raster-native path)
    max_cells = 2_000_000  # simple threshold; adjust as needed
    if raster.size > max_cells:
        raise ValueError(
            f"Raster has {raster.size} cells; convert-to-vector is disabled above {max_cells}. "
            "Consider raster-native processing or chunked workflows."
        )

    # Convert each raster cell to a polygon
    cells = []
    for i, y in enumerate(y_coords):
        for j, x in enumerate(x_coords):
            if origin == "center":
                cell = shapely_box(
                    x - x_step / 2.0,
                    y - y_step / 2.0,
                    x + x_step / 2.0,
                    y + y_step / 2.0,
                )
            else:
                cell = shapely_box(x, y, x + x_step, y + y_step)
            cells.append(
                {
                    unit_id_column: f"cell_{i}_{j}",
                    "geometry": cell,
                    "x": x,
                    "y": y,
                    "value": float(raster.values[i, j]),
                }
            )

    result = gpd.GeoDataFrame(cells, crs=crs)
    logger.info(f"Converted raster to {len(result)} vector units")
    return result


def create_h3_units(
    bounds: Tuple[float, float, float, float],
    resolution: int = 9,
    crs: str = DEFAULT_CRS,
) -> gpd.GeoDataFrame:
    """Create H3 hexagonal units."""
    if h3 is None:
        raise ImportError("h3 package required for H3 units")

    if len(bounds) != 4:
        raise ValueError("bounds must be a tuple of 4 values")

    if not (0 <= resolution <= 15):
        raise ValueError("H3 resolution must be between 0 and 15")

    xmin, ymin, xmax, ymax = bounds

    # Generate H3 hexagons covering the bounds
    hexagons = h3.polyfill(
        {
            "type": "Polygon",
            "coordinates": [
                [[xmin, ymin], [xmax, ymin], [xmax, ymax], [xmin, ymax], [xmin, ymin]]
            ],
        },
        resolution,
    )

    # Convert to GeoDataFrame
    cells = []
    for hex_id in hexagons:
        boundary = h3.h3_to_geo_boundary(hex_id)
        polygon = shapely_box(
            min(p[0] for p in boundary),
            min(p[1] for p in boundary),
            max(p[0] for p in boundary),
            max(p[1] for p in boundary),
        )
        cells.append({"h3_id": hex_id, "geometry": polygon})

    result = gpd.GeoDataFrame(cells, crs=DEFAULT_CRS)
    logger.info(f"Created {len(result)} H3 units")
    return result


def create_grid_units(
    bounds: Tuple[float, float, float, float], resolution: float, crs: str = DEFAULT_CRS
) -> gpd.GeoDataFrame:
    """Create regular grid units."""
    if len(bounds) != 4:
        raise ValueError("bounds must be a tuple of 4 values")

    if resolution <= 0:
        raise ValueError("resolution must be positive")

    xmin, ymin, xmax, ymax = bounds
    if xmin >= xmax or ymin >= ymax:
        raise ValueError("Invalid bounds")

    # Create grid cells
    x_coords = np.arange(xmin, xmax, resolution)
    y_coords = np.arange(ymin, ymax, resolution)

    cells = []
    for i, y in enumerate(y_coords):
        for j, x in enumerate(x_coords):
            cell = shapely_box(x, y, x + resolution, y + resolution)
            cells.append({"grid_id": f"cell_{i}_{j}", "geometry": cell, "x": x, "y": y})

    result = gpd.GeoDataFrame(cells, crs=crs)
    logger.info(f"Created {len(result)} grid units")
    return result
