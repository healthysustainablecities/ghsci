"""
POI (Points of Interest) extraction utilities.

Provides functions to extract POIs from OSM data using various sources
(PBF files, Overpass API, DuckDB) with flexible tag filtering.
"""

from .core import (
    extract_pois,
    extract_restaurants,
    extract_cafes,
    extract_schools,
    extract_hospitals,
    extract_shops,
)

__all__ = [
    "extract_pois",
    "extract_restaurants", 
    "extract_cafes",
    "extract_schools",
    "extract_hospitals",
    "extract_shops",
] 