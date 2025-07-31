"""
Modular filtering system for spatial data.

Provides composable filter functions for spatial, attribute, and OSM-specific filtering.
"""

from typing import Any, Dict, List, Tuple, Union
import logging
import pandas as pd

logger = logging.getLogger(__name__)

def apply_all_filters(data: Any, config: Dict[str, Any]) -> Any:
    """Apply all configured filters in sequence."""
    # Check if data is empty using pandas methods
    if hasattr(data, 'empty') and data.empty:
        return data
    elif data is None:
        return data
    
    # Spatial bounds filter
    if config.get('bounds'):
        data = spatial_filter(data, config['bounds'])
    
    # OSM tag filter
    if config.get('tags'):
        data = osm_tag_filter(data, config['tags'])
    
    # Attribute query filter
    if config.get('query'):
        data = attribute_filter(data, config['query'])
    
    return data

def spatial_filter(data: Any, bounds: List[float]) -> Any:
    """
    Filter spatial data by bounding box.
    
    Args:
        data: GeoPandas GeoDataFrame or similar
        bounds: [minx, miny, maxx, maxy] bounding box
    """
    try:
        from shapely.geometry import box
        
        # Validate bounds
        if not isinstance(bounds, (list, tuple)) or len(bounds) != 4:
            logger.warning(f"Invalid bounds format: {bounds}. Expected [minx, miny, maxx, maxy]")
            return data
        
        # Validate that all bounds are numeric
        if not all(isinstance(x, (int, float)) for x in bounds):
            logger.warning(f"Invalid bounds values: {bounds}. All values must be numeric")
            return data
        
        bbox = box(*bounds)
        
        if hasattr(data, 'geometry'):
            mask = data.geometry.intersects(bbox)
            return data[mask]
        else:
            return data
            
    except ImportError:
        logger.warning("shapely not available, skipping spatial filter")
        return data
    except Exception as e:
        logger.warning(f"Error in spatial filter: {e}. Returning original data")
        return data

def attribute_filter(data: Any, query: str) -> Any:
    """
    Filter data using pandas-style query expressions.
    
    Args:
        data: DataFrame-like object
        query: Query string (e.g., "population > 1000")
    """
    if hasattr(data, 'query'):
        try:
            return data.query(query)
        except Exception as e:
            logger.warning(f"Invalid query '{query}': {e}. Returning original data")
            return data
    else:
        # For non-pandas objects, return as-is
        return data

def osm_tag_filter(data: Any, tags: Dict[str, Any]) -> Any:
    """
    Filter OSM data by tags.
    
    Args:
        data: GeoPandas GeoDataFrame with OSM tags
        tags: Dict of tags to filter by
    """
    if not hasattr(data, 'columns'):
        return data
    
    # Handle empty data
    if hasattr(data, 'empty') and data.empty:
        return data
    
    # Start with all True mask
    mask = pd.Series([True] * len(data), index=data.index)
    
    for key, value in tags.items():
        if key not in data.columns:
            continue
            
        if value is True:
            # Key must exist and be non-null
            mask &= data[key].notna()
        elif value is False:
            # Key must not exist or be null
            mask &= data[key].isna()
        elif isinstance(value, (list, tuple, set)):
            # Key must be in the list
            mask &= data[key].isin(value)
        else:
            # Exact match
            mask &= (data[key] == value)
    
    return data[mask]

