"""
ghsci.spatial.datasources - Simple spatial data loading

A clean, user-friendly framework for loading spatial data.
"""

# Main function - the primary way to load data
from .core import load

# Direct loader functions - for specific formats
from .loaders import (
    load_pbf,
    load_geojson,
    load_shapefile,
    load_geopackage,
    load_raster,
    load_osmnx_graph,
    load_osmnx_features,
    load_csv,
    load_excel,
    load_json,
    load_parquet,
)

# Filtering functions - for data processing
from .filters import (
    spatial_filter,
    attribute_filter,
    osm_tag_filter,
)

# Plugin system - for extending with custom loaders
from .plugins import (
    register_loader,
    get_loader,
    list_loaders,
    unregister_loader,
)

__all__ = [
    # Main function
    "load",
    
    # Direct loaders
    "load_pbf",
    "load_geojson", 
    "load_shapefile",
    "load_geopackage",
    "load_raster",
    "load_osmnx_graph",
    "load_osmnx_features",
    "load_csv",
    "load_excel",
    "load_json",
    "load_parquet",
    
    # Filters
    "spatial_filter",
    "attribute_filter",
    "osm_tag_filter",
    
    # Plugin system
    "register_loader",
    "get_loader", 
    "list_loaders",
    "unregister_loader",
]