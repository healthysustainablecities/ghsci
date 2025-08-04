"""
Unified spatial utilities for the GHSCI framework.

This package provides a single, consistent location for all spatial utilities
including OSMnx operations, CRS handling, PBF storage, and spatial projections.
"""

# Import utilities for easy access
from .osmnx import (
    consolidate_intersections,
    extract_components,
    analyze_connectivity,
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
    extract_pois,
    extract_restaurants,
    extract_cafes,
    extract_schools,
    extract_hospitals,
    extract_shops,
)

# Import sample points utilities
from .sample_points import (
    generate_sample_points,
    filter_by_boundary,
    filter_by_open_spaces,
    extract_population_values,
    filter_by_population,
)

# Global convenience instance
projection_manager = SpatialProjectionManager()

__all__ = [
    # OSMnx utilities
    "consolidate_intersections",
    "extract_components", 
    "analyze_connectivity",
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
    "extract_pois",
    "extract_restaurants",
    "extract_cafes",
    "extract_schools", 
    "extract_hospitals",
    "extract_shops",
    
    # Sample points utilities
    "generate_sample_points",
    "filter_by_boundary",
    "filter_by_open_spaces",
    "extract_population_values",
    "filter_by_population",
]