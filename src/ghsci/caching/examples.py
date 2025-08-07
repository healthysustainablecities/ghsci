"""
Examples of using the GHSCI caching package.

This module demonstrates how to use the caching system in different scenarios.
"""

from typing import Any
from .core import cache, cache_key


def example_basic_caching():
    """Basic caching example."""
    
    def expensive_computation(param1: str, param2: int) -> str:
        """Simulate an expensive computation."""
        import time
        time.sleep(1)  # Simulate work
        return f"Result for {param1} and {param2}"
    
    # Generate cache key
    key = cache_key(param1="test", param2=42)
    
    # Get from cache or compute
    result = cache.get(key, lambda: expensive_computation("test", 42))
    
    return result


def example_with_custom_expiry():
    """Example with custom cache expiry."""
    
    def load_data() -> dict:
        return {"data": "fresh", "timestamp": "now"}
    
    # Cache for only 1 hour (instead of default 30 days)
    key = cache_key(data_type="hourly")
    result = cache.get(
        key, 
        load_data,
        max_age_days=1/24  # 1 hour = 1/24 days
    )
    
    return result


def example_force_refresh():
    """Example of forcing cache refresh."""
    
    def get_latest_data() -> dict:
        return {"version": "latest", "fresh": True}
    
    key = cache_key(data_type="latest")
    
    # Force refresh - skip cache even if valid
    result = cache.get(
        key,
        get_latest_data,
        force_refresh=True
    )
    
    return result


def example_different_data_types():
    """Example showing how different data types are cached."""
    
    # This would be cached as GeoTIFF (.tif)
    def load_raster_data():
        import xarray as xr
        import numpy as np
        # Create dummy DataArray with rioxarray extension
        data = xr.DataArray(np.random.rand(10, 10), dims=['x', 'y'])
        # Add rioxarray extension (would normally have this from rioxarray.open_rasterio)
        return data
    
    # This would be cached as GeoPackage (.gpkg)  
    def load_vector_data():
        import geopandas as gpd
        from shapely.geometry import Point
        # Create dummy GeoDataFrame
        return gpd.GeoDataFrame({
            'id': [1, 2, 3],
            'geometry': [Point(0, 0), Point(1, 1), Point(2, 2)]
        })
    
    # This would be cached as compressed pickle (.pkl)
    def load_other_data():
        return {"type": "other", "data": [1, 2, 3, 4, 5]}
    
    # Each will be saved in optimal format
    raster_key = cache_key(type="raster")
    vector_key = cache_key(type="vector") 
    other_key = cache_key(type="other")
    
    raster_result = cache.get(raster_key, load_raster_data)
    vector_result = cache.get(vector_key, load_vector_data)
    other_result = cache.get(other_key, load_other_data)
    
    return {
        'raster': type(raster_result).__name__,
        'vector': type(vector_result).__name__,
        'other': type(other_result).__name__
    }


if __name__ == "__main__":
    """Run examples."""
    print("=== GHSCI Caching Examples ===")
    
    print("\\n1. Basic caching:")
    result1 = example_basic_caching()
    print(f"   Result: {result1}")
    
    print("\\n2. Custom expiry:")
    result2 = example_with_custom_expiry()
    print(f"   Result: {result2}")
    
    print("\\n3. Force refresh:")
    result3 = example_force_refresh()
    print(f"   Result: {result3}")
    
    print("\\n4. Different data types:")
    result4 = example_different_data_types()
    print(f"   Result: {result4}")
    
    # Show cache info
    from .utils import cache_info
    info = cache_info()
    print(f"\\nCache now has {info['total_files']} files, {info['total_size_mb']} MB")