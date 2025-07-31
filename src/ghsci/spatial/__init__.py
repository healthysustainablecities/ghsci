"""
ghsci.spatial - Simplified spatial analysis tools

This package provides easy-to-use spatial data extraction and analysis tools.
"""

# Simple data loading
from .datasources import load

# Unified POI extraction
from .utils.pois import extract_pois, extract_restaurants, extract_cafes, extract_schools, extract_hospitals, extract_shops

__all__ = [
    # Simple data loading
    'load',
    
    # Core POI functionality
    'extract_pois',
    'extract_restaurants',
    'extract_cafes', 
    'extract_schools',
    'extract_hospitals',
    'extract_shops',
]