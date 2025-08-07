"""
GHSCI Caching Package

Universal caching system for all data types with smart defaults and format-specific optimizations.

Key Features:
- Type-based format selection (xarray → GeoTIFF, GeoPandas → GeoPackage, etc.)
- Automatic compression and optimization
- Smart cleanup with size and age limits
- Production-ready performance and reliability

Usage:
    from ghsci.caching import cache, cache_key
    
    # Simple usage
    data = cache.get(cache_key(param1=value1), loader_function)
    
    # Cache management
    from ghsci.caching import clear_cache, reset_cache, cache_info
"""

from .core import Cache, cache, cache_key
from .utils import clear_cache, reset_cache, cache_info

__all__ = [
    'Cache',
    'cache', 
    'cache_key',
    'clear_cache',
    'reset_cache', 
    'cache_info'
]

__version__ = '1.0.0'