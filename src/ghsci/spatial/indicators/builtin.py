"""Built-in spatial indicators."""

from typing import Dict, Any, Union
import logging
import geopandas as gpd
import xarray as xr
import numpy as np
import pandas as pd
from shapely.geometry import Point

from .indicator import RasterIndicator
from .spatial_units import create_grid_units, create_raster_units, raster_to_vector_units
from ..utils.spatial_projections import projected_context

# Optional imports
try:
    from ghsci.settings import config
except ImportError:
    config = None

try:
    from ghsci.spatial.datasources import load
except ImportError:
    load = None

try:
    from ghsci.spatial.utils.osmnx import extract_components
except ImportError:
    extract_components = None

logger = logging.getLogger(__name__)
LayerType = Union[gpd.GeoDataFrame, Any]


def _walkable_street_density_raster(layers: Dict[str, LayerType], **params) -> xr.DataArray:
    """Compute walkable street density as raster."""
    resolution = params.get("resolution", 100)
    network_type = params.get("network_type", "walk")
    
    # Check if roads layer is provided
    if "roads" in layers:
        streets_gdf = layers["roads"]
        if not isinstance(streets_gdf, gpd.GeoDataFrame):
            raise ValueError("roads layer must be a GeoDataFrame")
        logger.info("Using provided roads layer for street density computation")
        bounds = streets_gdf.total_bounds
    else:
        # Fetch roads from OSM as fallback
        if config is not None:
            place = params.get("place") or config.region
        else:
            place = params.get("place")
            if place is None:
                raise ValueError("place parameter required when config not available and no roads layer provided")
        
        logger.info(f"Fetching roads from OSM for place: {place}")
        
        # Load OSMnx network
        if load is None:
            raise ImportError("ghsci.spatial.datasources.load is required for OSM fetching")
        
        network_graph = load(place, format="osmnx_graph", network_type=network_type)
        
        # Extract street geometries
        if extract_components is None:
            raise ImportError("ghsci.spatial.utils.osmnx.extract_components is required")
        
        components = extract_components(network_graph, include_intersections=False)
        streets_gdf = components["edges"]
        bounds = streets_gdf.total_bounds
    
    # Create spatial units automatically based on data bounds
    spatial_units = create_raster_units(bounds, resolution)
    logger.info(f"Created spatial units with bounds {bounds} and resolution {resolution}")
    
    # Convert raster to vector polygons for intersection
    raster_polygons = raster_to_vector_units(spatial_units)
    
    # Efficient vector-vector intersection
    joined = gpd.sjoin(streets_gdf, raster_polygons, predicate="intersects")
    
    # Calculate street length per cell with accurate projection
    with projected_context(joined, "length") as projected_joined:
        length_by_cell = projected_joined.groupby("index_right")["geometry"].apply(
            lambda x: x.length.sum() if len(x) > 0 else 0
        )
    
    # Create result raster with same structure as spatial units
    result_raster = spatial_units.copy()
    
    # Fill raster with street length values
    result_raster.values = np.zeros(result_raster.shape)
    
    # Map cell indices to raster positions
    for cell_idx, length in length_by_cell.items():
        if cell_idx < len(raster_polygons):
            # Calculate row and col based on actual raster dimensions
            rows, cols = result_raster.shape
            row = cell_idx // cols
            col = cell_idx % cols
            if row < rows and col < cols:
                result_raster.values[row, col] = length
    
    return result_raster


# Built-in indicator
walkable_street_density_indicator = RasterIndicator(
    name="walkable_street_density",
    compute_func=_walkable_street_density_raster,
    description="Walkable street density per raster cell. Uses provided roads layer or fetches from OSM.",
    units="meters/cell",
    required_layers=[],  # No layers strictly required
    optional_layers=["roads"],  # Can provide "roads" layer for custom data
    parameters={
        "resolution": 100,  # meters (100x100m cells)
        "network_type": "walk",  # OSMnx network type (only used when fetching from OSM)
        "place": None  # Will use config.region if None (only used when fetching from OSM)
    }
)