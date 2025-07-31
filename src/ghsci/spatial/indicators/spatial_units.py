"""Spatial units creation utilities."""

from typing import Tuple, Union, Optional
import logging
import geopandas as gpd
import numpy as np
import xarray as xr
from shapely.geometry import box as shapely_box
from ..utils.spatial_projections import get_crs

# Optional imports
try:
    import h3
except ImportError:
    h3 = None

logger = logging.getLogger(__name__)


def create_vector_units(
    polygons: gpd.GeoDataFrame,
    unit_id_column: str = "unit_id",
    crs: str = "EPSG:4326",
) -> gpd.GeoDataFrame:
    """Create vector units from polygons."""
    if len(polygons) == 0:
        raise ValueError("Polygons GeoDataFrame is empty")
    
    if 'geometry' not in polygons.columns:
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
    crs: str = "EPSG:4326",
    fill_value: float = 0.0
) -> xr.DataArray:
    """Create raster units."""
    if len(bounds) != 4:
        raise ValueError("bounds must be a tuple of 4 values")
    
    if resolution <= 0:
        raise ValueError("resolution must be positive")
    
    xmin, ymin, xmax, ymax = bounds
    if xmin >= xmax or ymin >= ymax:
        raise ValueError("Invalid bounds")
    
    # Check if CRS is geographic (degrees) or projected (meters)
    
    # Check if CRS is geographic (degrees) or projected (meters)
    is_geographic = False
    if crs == "EPSG:4326" or crs.startswith("EPSG:4326"):
        is_geographic = True
    elif "4326" in str(crs):
        is_geographic = True
    else:
        # For other CRS, assume projected (meters)
        is_geographic = False
    
    # Convert resolution from meters to CRS units if needed
    if is_geographic:
        # Geographic CRS (degrees) - convert meters to degrees
        # Approximate conversion: 1 degree ≈ 111,000 meters at equator
        resolution_crs_units = resolution / 111000
        logger.info(f"Converting {resolution}m resolution to {resolution_crs_units:.6f} degrees")
    else:
        # Projected CRS (meters) - use resolution as-is
        resolution_crs_units = resolution
        logger.info(f"Using {resolution}m resolution (projected CRS)")
    
    # Create coordinate arrays
    x_coords = np.arange(xmin, xmax + resolution_crs_units, resolution_crs_units)
    y_coords = np.arange(ymin, ymax + resolution_crs_units, resolution_crs_units)
    
    # Create DataArray
    raster = xr.DataArray(
        np.full((len(y_coords), len(x_coords)), fill_value),
        coords={'y': y_coords, 'x': x_coords},
        dims=['y', 'x'],
        attrs={'crs': crs}
    )
    
    logger.info(f"Created raster with shape {raster.shape}")
    return raster


def raster_from_layer(
    layer: gpd.GeoDataFrame,
    resolution: float,
    fill_value: float = 0.0
) -> xr.DataArray:
    """Create raster units matching a layer's bounds and CRS."""
    if len(layer) == 0:
        raise ValueError("Layer is empty")
    
    bounds = layer.total_bounds
    crs = get_crs(layer) or "EPSG:4326"
    
    return create_raster_units(bounds, resolution, crs, fill_value)


def raster_to_vector_units(raster: xr.DataArray, unit_id_column: str = "unit_id") -> gpd.GeoDataFrame:
    """Convert raster to vector units."""
    if raster.size == 0:
        raise ValueError("Raster is empty")
    
    crs = raster.attrs.get('crs', 'EPSG:4326')
    
    # Get raster dimensions and coordinate steps
    rows, cols = raster.shape
    x_coords = raster.x.values
    y_coords = raster.y.values
    
    # Calculate cell size more robustly
    if len(x_coords) > 1:
        x_step = x_coords[1] - x_coords[0]
    else:
        x_step = 1.0  # fallback
    
    if len(y_coords) > 1:
        y_step = y_coords[1] - y_coords[0]
    else:
        y_step = 1.0  # fallback
    
    # Convert each raster cell to a polygon
    cells = []
    for i, y in enumerate(y_coords):
        for j, x in enumerate(x_coords):
            cell = shapely_box(x, y, x + x_step, y + y_step)
            cells.append({
                unit_id_column: f"cell_{i}_{j}",
                'geometry': cell,
                'x': x,
                'y': y,
                'value': float(raster.values[i, j])
            })
    
    result = gpd.GeoDataFrame(cells, crs=crs)
    logger.info(f"Converted raster to {len(result)} vector units")
    return result


def create_h3_units(
    bounds: Tuple[float, float, float, float],
    resolution: int = 9,
    crs: str = "EPSG:4326"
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
            "coordinates": [[
                [xmin, ymin], [xmax, ymin], [xmax, ymax], [xmin, ymax], [xmin, ymin]
            ]]
        },
        resolution
    )
    
    # Convert to GeoDataFrame
    cells = []
    for hex_id in hexagons:
        boundary = h3.h3_to_geo_boundary(hex_id)
        polygon = shapely_box(
            min(p[0] for p in boundary),
            min(p[1] for p in boundary),
            max(p[0] for p in boundary),
            max(p[1] for p in boundary)
        )
        cells.append({
            'h3_id': hex_id,
            'geometry': polygon
        })
    
    result = gpd.GeoDataFrame(cells, crs="EPSG:4326")
    logger.info(f"Created {len(result)} H3 units")
    return result


def create_grid_units(
    bounds: Tuple[float, float, float, float],
    resolution: float,
    crs: str = "EPSG:4326"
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
            cells.append({
                'grid_id': f"cell_{i}_{j}",
                'geometry': cell,
                'x': x,
                'y': y
            })
    
    result = gpd.GeoDataFrame(cells, crs=crs)
    logger.info(f"Created {len(result)} grid units")
    return result