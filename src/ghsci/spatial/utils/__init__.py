"""
Unified spatial utilities for the GHSCI framework.

This package provides a single, consistent location for all spatial utilities
including OSMnx operations, CRS handling, PBF storage, and spatial projections.
"""

# Import utilities for easy access
from .osmnx import (
    store_network,
    store_place_network,
)

from .spatial_projections import (
    SpatialProjectionManager,
    get_optimal_crs,
    get_crs,
    transform_crs,
    projected_context,
    with_accurate_projection,
    SpatialProjectionError,
)

from .osm import (
    store_pbf,
    store_place,
)

# Import POI utilities
from .pois import (
    extract_pois_from_duckdb,
    extract_pois_from_overpass, 
    extract_pois_from_pbf,
    extract_pois_from_geodataframe,
    load_tags_from_csv,
)

# Import sample points utilities
from .sample_points import (
    generate_sample_points,
    DEFAULT_SAMPLING_INTERVAL,
    MAX_POINTS_PER_EDGE,
)

# Global convenience instance
projection_manager = SpatialProjectionManager()

__all__ = [
    # OSMnx utilities
    "store_network",
    "store_place_network",
    
    # Spatial projections
    "SpatialProjectionManager",
    "get_optimal_crs",
    "get_crs",
    "transform_crs",
    "projected_context",
    "with_accurate_projection",
    "SpatialProjectionError",
    "projection_manager",
    
    # PBF utilities
    "store_pbf",
    "store_place",
    
    # POI utilities
    "extract_pois_from_duckdb",
    "extract_pois_from_overpass", 
    "extract_pois_from_pbf",
    "extract_pois_from_geodataframe",
    "load_tags_from_csv",
    
    # Sample points utilities
    "generate_sample_points",
    "DEFAULT_SAMPLING_INTERVAL",
    "MAX_POINTS_PER_EDGE",
]