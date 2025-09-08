"""
ghsci.spatial - Simplified spatial analysis tools

This package provides easy-to-use spatial data extraction and analysis tools.
"""

# Simple data loading
from .datasources import load

# Source-specific POI extraction
from .utils.pois import (
    extract_pois_from_duckdb,
    extract_pois_from_geodataframe,
    extract_pois_from_overpass,
    extract_pois_from_pbf,
)

__all__ = [
    # Simple data loading
    "load",
    # Source-specific POI functionality
    "extract_pois_from_duckdb",
    "extract_pois_from_overpass",
    "extract_pois_from_pbf",
    "extract_pois_from_geodataframe",
]
