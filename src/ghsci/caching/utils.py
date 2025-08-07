"""
Utility functions for cache management.

This module provides convenient wrapper functions for common cache operations
using the global cache instance.
"""

from typing import Any, Dict

from .core import cache


def clear_cache(pattern: str = "*") -> Dict[str, Any]:
    """Clear cache files matching pattern.
    
    Args:
        pattern: Glob pattern to match files (default: all files)
        
    Returns:
        Dict with cleanup statistics
        
    Example:
        >>> clear_cache()  # Clear all cache files
        >>> clear_cache("population_*")  # Clear files starting with "population_"
    """
    try:
        return cache.clear(pattern)
    except Exception as e:
        return {"files_removed": 0, "space_freed_mb": 0.0, "error": str(e)}


def reset_cache() -> Dict[str, Any]:
    """Reset entire cache directory.
    
    Returns:
        Dict with reset statistics
        
    Example:
        >>> reset_cache()  # Nuclear option - removes everything
    """
    return cache.reset()


def cache_info() -> Dict[str, Any]:
    """Get cache information and statistics.
    
    Returns:
        Dict with cache statistics including:
        - total_files: Number of cached files
        - total_size_mb: Total cache size in MB
        - age_distribution: Files by age buckets
        - configuration: Cache settings
        
    Example:
        >>> info = cache_info()
        >>> print(f"Cache has {info['total_files']} files, {info['total_size_mb']} MB")
    """
    return cache.info()