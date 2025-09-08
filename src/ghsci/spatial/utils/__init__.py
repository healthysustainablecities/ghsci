"""
Unified spatial utilities for the GHSCI framework.

This package provides a single, consistent location for all spatial utilities
including OSMnx operations, CRS handling, PBF storage, and spatial projections.
"""

# Import geometry utilities
from .geometry import (
    no_boundary_params_provided,
    normalize_boundary_from_kwargs,
    normalize_geometry_from_kwargs,
    normalize_geometry_input,
)
from .osm import store_pbf, store_place

# Import utilities for easy access
from .osmnx import store_network, store_place_network

# Import POI utilities
from .pois import (
    extract_pois_from_duckdb,
    extract_pois_from_geodataframe,
    extract_pois_from_overpass,
    extract_pois_from_pbf,
    load_tags_from_csv,
)

# Import population utilities
from .population import fetch_ghs_pop, load_population_density

# Raster utilities
from .raster import rasterize_points_to_counts, rasterize_points_to_counts_from_xy

# Import sample points utilities
from .sample_points import (
    DEFAULT_SAMPLING_INTERVAL,
    MAX_POINTS_PER_EDGE,
    generate_sample_points,
)
from .spatial_projections import (
    SpatialProjectionError,
    SpatialProjectionManager,
    get_crs,
    get_optimal_crs,
    projected_context,
    transform_crs,
    with_accurate_projection,
)

# Global convenience instance
projection_manager = SpatialProjectionManager()

__all__ = [
    # Geometry utilities
    "normalize_geometry_input",
    "no_boundary_params_provided",
    "normalize_geometry_from_kwargs",
    "normalize_boundary_from_kwargs",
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
    # Population utilities
    "fetch_ghs_pop",
    "load_population_density",
    # Raster utilities
    "rasterize_points_to_counts",
    "rasterize_points_to_counts_from_xy",
]
