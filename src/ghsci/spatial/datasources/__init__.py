"""
ghsci.spatial.datasources - Simple spatial data loading

A clean, user-friendly framework for loading spatial data.
"""

# Main function - the primary way to load data
from .core import load

# Filtering functions - for data processing
from .filters import attribute_filter, osm_tag_filter, spatial_filter

# Direct loader functions - for specific formats
from .loaders import (
    load_csv,
    load_excel,
    load_geojson,
    load_geopackage,
    load_json,
    load_osmnx_features,
    load_osmnx_graph,
    load_overpass_features,
    load_parquet,
    load_pbf,
    load_raster,
    load_shapefile,
)

# Plugin system - for extending with custom loaders
from .plugins import get_loader, list_loaders, register_loader, unregister_loader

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
    "load_overpass_features",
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
