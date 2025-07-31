"""
Simple POI (Points of Interest) extraction utility.

Extracts POIs from OSM data using key-value pairs, with support for 
multiple data sources (PBF, Overpass API, DuckDB).
"""

import pandas as pd
import geopandas as gpd
from typing import Dict, Any, Union, Tuple
import logging
import os

from ...datasources import load
from ...storage import create as create_backend
from ....settings import load_config

logger = logging.getLogger(__name__)


def _load_tags_from_csv(file_path: str) -> Dict[str, Any]:
    """
    Load tags dictionary from CSV file.
    
    Args:
        file_path: Path to CSV file with 'key' and 'value' columns
        
    Returns:
        Dictionary mapping keys to values
        
    Raises:
        ValueError: If CSV file doesn't have required columns or is malformed
        FileNotFoundError: If file doesn't exist
    """
    if not file_path or not isinstance(file_path, str):
        raise ValueError("File path must be a non-empty string")
    
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Tags file not found: {file_path}")
    
    if not file_path.lower().endswith('.csv'):
        raise ValueError(f"File must have .csv extension: {file_path}")
    
    try:
        df = pd.read_csv(file_path)
        
        # Check for required columns
        if 'key' not in df.columns or 'value' not in df.columns:
            raise ValueError(f"CSV file must have 'key' and 'value' columns. Found: {list(df.columns)}")
        
        # Validate data
        if len(df) == 0:
            raise ValueError("CSV file is empty")
        
        # Convert to dictionary, handling multiple values for same key
        tags = {}
        for idx, row in df.iterrows():
            if pd.isna(row['key']) or str(row['key']).strip() == '':
                raise ValueError(f"Row {idx + 1}: 'key' column cannot be empty")
            
            key = str(row['key']).strip()
            value = row['value']
            
            # Handle different value types
            if pd.isna(value) or value == '':
                value = True  # Key exists (any value)
            elif isinstance(value, str):
                # Try to convert string values to appropriate types
                if value.lower() == 'true':
                    value = True
                elif value.lower() == 'false':
                    value = False
                elif value.startswith('[') and value.endswith(']'):
                    # Handle list values like "[restaurant, cafe]"
                    value = [v.strip() for v in value[1:-1].split(',')]
            
            # Handle multiple values for same key
            if key in tags:
                # Key already exists, convert to list if not already
                if isinstance(tags[key], list):
                    # Already a list, append the new value
                    if isinstance(value, list):
                        tags[key].extend(value)
                    else:
                        tags[key].append(value)
                else:
                    # Convert existing single value to list and add new value
                    if isinstance(value, list):
                        tags[key] = [tags[key]] + value
                    else:
                        tags[key] = [tags[key], value]
            else:
                # First occurrence of this key
                tags[key] = value
        
        if not tags:
            raise ValueError("No valid tag entries found in CSV file")
        
        logger.info(f"Loaded {len(tags)} tag filters from {file_path}")
        return tags
        
    except pd.errors.EmptyDataError:
        raise ValueError(f"CSV file is empty: {file_path}")
    except pd.errors.ParserError as e:
        raise ValueError(f"CSV file is malformed: {file_path}. Error: {e}")
    except Exception as e:
        raise ValueError(f"Error reading tags file {file_path}: {e}")


def _resolve_tags(tags: Union[Dict[str, Any], str, None]) -> Dict[str, Any]:
    """
    Resolve tags from various input types.
    
    Args:
        tags: Tags dictionary, file path, or None
        
    Returns:
        Resolved tags dictionary
        
    Raises:
        ValueError: If tags format is invalid
    """
    if tags is None:
        # Try to load from config
        try:
            config = load_config()
            if hasattr(config, 'osm_pois_file') and config.osm_pois_file:
                # Convert pathlib.Path to string if needed
                file_path = str(config.osm_pois_file)
                return _load_tags_from_csv(file_path)
            else:
                raise ValueError("No tags provided and no default tags file configured in config.osm_pois_file")
        except Exception as e:
            raise ValueError(f"Failed to load default tags from config: {e}")
    
    elif isinstance(tags, str):
        # Treat as file path
        return _load_tags_from_csv(tags)
    elif hasattr(tags, '__str__') and not isinstance(tags, (dict, int, float, bool)):
        # Handle pathlib.Path objects (but not dictionaries or numbers)
        file_path = str(tags)
        return _load_tags_from_csv(file_path)
    
    elif isinstance(tags, dict):
        # Validate dictionary format
        if not tags:
            raise ValueError("Tags dictionary cannot be empty")
        
        for key, value in tags.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError(f"Invalid tag key: {key}. Keys must be non-empty strings")
            if value is not None and not isinstance(value, (str, bool, list, int, float)):
                raise ValueError(f"Invalid tag value for key '{key}': {value}. Values must be string, bool, list, number, or None")
        
        return tags
    
    else:
        raise ValueError(f"Invalid tags type: {type(tags)}. Expected dict, str (file path), or None")


def extract_pois(
    source: Union[str, Tuple[float, float, float, float], gpd.GeoDataFrame],
    tags: Union[Dict[str, Any], str, None] = None,
    **load_kwargs
) -> gpd.GeoDataFrame:
    """
    Extract POIs from OSM data using tags with OR logic.
    
    Args:
        source: OSM data source, one of:
            - str: Place name (e.g., "Moncalieri, Italy") or file path
            - Tuple[float, float, float, float]: Bounding box (left, bottom, right, top)
            - GeoDataFrame: Already loaded spatial data
        tags: OSM key-value pairs for filtering. Can be:
              - Dict: {"amenity": "restaurant"}
              - Str: Path to CSV file with 'key' and 'value' columns
              - None: Uses config.osm_pois_file
        **load_kwargs: Additional arguments for data loading
        
    Returns:
        GeoDataFrame with POI points (centroids for polygons), in the native CRS of the data source.
        Uses OR logic: features matching ANY tag condition are included.
        
    Raises:
        ValueError: If source or tags are invalid
        FileNotFoundError: If source file doesn't exist
        
    Examples:
        >>> # Extract restaurants from place
        >>> pois = extract_pois("Turin, Italy", tags={"amenity": "restaurant"})
        
        >>> # Extract restaurants from bounding box
        >>> pois = extract_pois((7.5, 44.9, 7.6, 45.0), tags={"amenity": "restaurant"})
        
        >>> # Extract multiple amenity types (OR logic)
        >>> pois = extract_pois("Monaco", tags={"amenity": ["restaurant", "cafe"]})
        
        >>> # Extract from existing GeoDataFrame
        >>> pois = extract_pois(gdf, tags={"building": "school"})
        
        >>> # Load tags from CSV file
        >>> pois = extract_pois("Monaco", tags="poi_tags.csv")
        
        >>> # Use default tags from config
        >>> pois = extract_pois("Monaco")  # Uses config.osm_pois_file
    """
    
    
    if isinstance(source, str):
        if not source.strip():
            raise ValueError("Source string cannot be empty")
        if source.lower().endswith('.pbf') and not os.path.exists(source):
            raise FileNotFoundError(f"PBF file not found: {source}")
    elif isinstance(source, tuple):
        if len(source) != 4:
            raise ValueError(f"Bounding box must have exactly 4 coordinates (left, bottom, right, top), got {len(source)}")
        if not all(isinstance(x, (int, float)) for x in source):
            raise ValueError("All bounding box coordinates must be numbers")
        _validate_bbox(source)
    elif not isinstance(source, gpd.GeoDataFrame):
        raise ValueError(f"Invalid source type: {type(source)}. Expected string, tuple, or GeoDataFrame")
    
    # Resolve tags from various input types
    resolved_tags = _resolve_tags(tags)
    
    # Load data if source is a string or tuple
    if isinstance(source, (str, tuple)):
        data = _load_osm_data(source, resolved_tags, **load_kwargs)
    else:
        data = source
    
    if data is None or len(data) == 0:
        return gpd.GeoDataFrame(columns=['geometry'])
    
    # Apply filtering based on source type
    if isinstance(source, (str, tuple)):
        # Data is already filtered by _load_osm_data
        filtered = data
    else:
        # For GeoDataFrame input, apply filtering manually
        filtered = _filter_by_tags_unified(data, resolved_tags, logic="OR")
    
    if len(filtered) == 0:
        logger.warning(f"No features found matching tags: {resolved_tags}")
        return gpd.GeoDataFrame(columns=['geometry'], crs=filtered.crs if hasattr(filtered, 'crs') else None)
    
    # Convert to points (centroids for polygons)
    pois = _convert_to_points(filtered)
    
    logger.info(f"Extracted {len(pois)} POIs matching tags: {resolved_tags}")
    return pois


def _load_osm_data(
    source: Union[str, Tuple[float, float, float, float]],
    tags: Dict[str, Any],
    **kwargs
) -> gpd.GeoDataFrame:
    """Load OSM data from various sources with automatic type detection."""
    
    # Handle bounding box tuples
    if isinstance(source, tuple):
        # Use bounding box with OSMnx directly
        from ...datasources.loaders import load_osmnx_features
        try:
            data = load_osmnx_features(tags=tags, bounds=source, **kwargs)
            return data  # Data is already filtered by OSMnx, no need for additional filtering
        except Exception as e:
            # Check if it's an OSMnx InsufficientResponseError or similar
            if "InsufficientResponseError" in str(type(e).__name__) or "No matching features" in str(e):
                logger.warning(f"No features found in bounding box {source} with tags {tags}")
                return gpd.GeoDataFrame(columns=['geometry'])
            else:
                raise  # Re-raise other exceptions
    
    # Handle string sources
    source_type = _detect_source_type(source)
    
    try:
        if source_type == "duckdb":
            # For DuckDB, use SQL-based filtering
            return _load_from_duckdb(source, tags, **kwargs)
        elif source_type == "pbf":
            # For PBF files, load all data and filter with unified function
            data = load(source, format="pbf", **kwargs)
            return _filter_by_tags_unified(data, tags, logic="OR")
        elif source_type == "overpass":
            # For Overpass API, download data with user's specific tags (no double filtering)
            # Pass user tags directly to OSMnx for efficient Overpass API queries
            data = load(source, format="osmnx_features", tags=tags, **kwargs)
            return data  # Data is already filtered by OSMnx, no need for additional filtering
        else:
            # Try auto-detection without tags, then filter
            data = load(source, **kwargs)
            return _filter_by_tags_unified(data, tags, logic="OR")
    except Exception as e:
        # Check if it's an OSMnx InsufficientResponseError or similar
        if "InsufficientResponseError" in str(type(e).__name__) or "No matching features" in str(e):
            logger.warning(f"No features found for source '{source}' with tags {tags}")
            return gpd.GeoDataFrame(columns=['geometry'])
        else:
            raise  # Re-raise other exceptions


def _detect_source_type(source: str) -> str:
    """Detect source type from source string."""
    if not source or not isinstance(source, str):
        raise ValueError("Source must be a non-empty string")
    
    source_lower = source.lower()
    if source_lower.endswith('.pbf'):
        if not os.path.exists(source):
            raise FileNotFoundError(f"PBF file not found: {source}")
        return "pbf"
    elif source_lower.endswith('.duckdb'):
        if not os.path.exists(source):
            raise FileNotFoundError(f"DuckDB file not found: {source}")
        return "duckdb"
    elif source_lower.startswith('duckdb://'):
        # DuckDB connection string format: duckdb:///path#table
        return "duckdb"
    elif source_lower in ['osm_features', 'osm_points', 'osm_polygons', 'osm_lines']:
        # Common DuckDB table names
        return "duckdb"
    else:
        # Assume place name for Overpass API
        if not source.strip():
            raise ValueError("Place name cannot be empty")
        return "overpass"


def _build_map_tag_query(tags: Dict[str, Any]) -> str:
    """Build SQL WHERE clause for Map-based tag filtering."""
    if not tags:
        return "1=1"  # No filtering
    
    conditions = []
    for key, value in tags.items():
        # Escape single quotes in key and value
        safe_key = key.replace("'", "''")
        
        if value is True:
            # Key exists (any non-null value)
            conditions.append(f"tags['{safe_key}'] IS NOT NULL")
        elif isinstance(value, list):
            # Multiple allowed values
            safe_values = [str(v).replace("'", "''") for v in value]
            value_list = "', '".join(safe_values)
            conditions.append(f"tags['{safe_key}'] IN ('{value_list}')")
        else:
            # Single value
            safe_value = str(value).replace("'", "''")
            conditions.append(f"tags['{safe_key}'] = '{safe_value}'")
    
    return " OR ".join(conditions) if conditions else "1=1"


def _load_from_duckdb(
    source: str,
    tags: Dict[str, Any],
    **kwargs
) -> gpd.GeoDataFrame:
    """Load data from DuckDB storage with SQL-based tag filtering."""
    backend = create_backend("duckdb")
    
    # Extract table name from source
    if source.startswith('duckdb://'):
        # Parse connection string: duckdb:///path#table
        if '#' in source:
            table_name = source.split('#')[-1]
        else:
            raise ValueError(f"Invalid DuckDB connection string format: {source}")
    else:
        # Use source as table name (e.g., "osm_features")
        table_name = source
    
    try:
        # Build SQL WHERE clause for Map-based tag filtering
        where_clause = _build_map_tag_query(tags)
        
        # Construct complete SQL query
        sql_query = f"SELECT * FROM {table_name} WHERE {where_clause}"
        
        # Use backend.query() to execute the complete SQL query
        data = backend.query(sql_query)
        
        if len(data) == 0:
            logger.info(f"No data found in DuckDB table '{table_name}' with tags: {tags}")
            return gpd.GeoDataFrame()
        
        return data
        
    except Exception as e:
        raise RuntimeError(f"Failed to load from DuckDB table '{table_name}': {str(e)}")


def _filter_by_tags_unified(
    data: gpd.GeoDataFrame,
    tags: Dict[str, Any],
    logic: str = "OR"
) -> gpd.GeoDataFrame:
    """
    Unified filter function that handles both Map-based tags and individual columns.
    
    Args:
        data: GeoDataFrame with either Map-based 'tags' column or individual tag columns
        tags: Dictionary of key-value pairs to filter by
        logic: "OR" or "AND" logic for combining conditions
        
    Returns:
        Filtered GeoDataFrame
    """
    if len(data) == 0:
        return data
    
    # Validate logic parameter
    logic = logic.upper()
    if logic not in ["OR", "AND"]:
        raise ValueError(f"Invalid logic parameter: {logic}. Must be 'OR' or 'AND'")
    
    # Detect data structure
    has_map_tags = 'tags' in data.columns and len(data) > 0 and hasattr(data['tags'].iloc[0], 'get')
    
    # Build conditions for each tag
    conditions = []
    
    for key, value in tags.items():
        if has_map_tags:
            # Map-based tags structure (e.g., from PBF or DuckDB)
            if value is True:
                # Key exists (any non-null value)
                condition = data['tags'].apply(lambda x: key in x and x[key] is not None)
            elif isinstance(value, list):
                # Multiple allowed values
                condition = data['tags'].apply(lambda x: key in x and x[key] in value)
            else:
                # Single value
                condition = data['tags'].apply(lambda x: key in x and x[key] == value)
        else:
            # Individual tag columns structure (e.g., from Overpass)
            if key not in data.columns:
                # Key doesn't exist in data, skip this condition
                continue
            
            if value is True:
                # Key exists (any non-null value)
                condition = data[key].notna() & (data[key] != '')
            elif isinstance(value, list):
                # Multiple allowed values
                condition = data[key].isin(value)
            else:
                # Single value
                condition = data[key] == value
        
        conditions.append(condition)
    
    if not conditions:
        # No valid conditions found, return empty DataFrame
        return gpd.GeoDataFrame(columns=data.columns, crs=data.crs)
    
    # Combine conditions based on specified logic
    if logic == "OR":
        # OR logic: any condition can be true
        combined_condition = conditions[0]
        for condition in conditions[1:]:
            combined_condition = combined_condition | condition
    else:  # AND logic
        # AND logic: all conditions must be true
        combined_condition = conditions[0]
        for condition in conditions[1:]:
            combined_condition = combined_condition & condition
    
    # Apply the combined condition
    filtered_data = data[combined_condition]
    
    return filtered_data


def _filter_by_tags(
    data: gpd.GeoDataFrame,
    tags: Dict[str, Any],
    logic: str = "OR"
) -> gpd.GeoDataFrame:
    """Filter data by OSM key-value pairs using specified logic (OR/AND). Internal function."""
    # Use the unified filtering function
    return _filter_by_tags_unified(data, tags, logic)


def _convert_to_points(data: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Convert geometries to points (centroids for polygons)."""
    if len(data) == 0:
        return data
    
    # Create centroids for polygon geometries
    points = data.copy()
    points.geometry = data.geometry.apply(
        lambda geom: geom.centroid if geom and hasattr(geom, 'centroid') else geom
    )
    
    # Filter out null geometries
    points = points[points.geometry.notna()]
    
    return points


def _validate_bbox(bounds: Tuple[float, float, float, float]) -> None:
    """
    Validate bounding box coordinates.
    
    Args:
        bounds: Bounding box as (left, bottom, right, top)
        
    Raises:
        ValueError: If coordinates are invalid
    """
    left, bottom, right, top = bounds
    
    # Check coordinate ranges
    if not (-180 <= left <= 180 and -180 <= right <= 180):
        raise ValueError("Longitude must be between -180 and 180")
    if not (-90 <= bottom <= 90 and -90 <= top <= 90):
        raise ValueError("Latitude must be between -90 and 90")
    
    # Check logical order
    if left >= right:
        raise ValueError("Left coordinate must be less than right coordinate")
    if bottom >= top:
        raise ValueError("Bottom coordinate must be less than top coordinate")
    
    # Check reasonable size (optional)
    if (right - left) > 10 or (top - bottom) > 10:
        raise ValueError("Bounding box too large (max 10 degrees)")


# Convenience functions for common POI types
def extract_restaurants(source: Union[str, Tuple[float, float, float, float], gpd.GeoDataFrame], **kwargs) -> gpd.GeoDataFrame:
    """Extract restaurants from OSM data."""
    return extract_pois(source, tags={"amenity": "restaurant"}, **kwargs)


def extract_cafes(source: Union[str, Tuple[float, float, float, float], gpd.GeoDataFrame], **kwargs) -> gpd.GeoDataFrame:
    """Extract cafes from OSM data."""
    return extract_pois(source, tags={"amenity": "cafe"}, **kwargs)


def extract_schools(source: Union[str, Tuple[float, float, float, float], gpd.GeoDataFrame], **kwargs) -> gpd.GeoDataFrame:
    """Extract schools from OSM data."""
    return extract_pois(source, tags={"amenity": "school"}, **kwargs)


def extract_hospitals(source: Union[str, Tuple[float, float, float, float], gpd.GeoDataFrame], **kwargs) -> gpd.GeoDataFrame:
    """Extract hospitals from OSM data."""
    return extract_pois(source, tags={"amenity": "hospital"}, **kwargs)


def extract_shops(source: Union[str, Tuple[float, float, float, float], gpd.GeoDataFrame], **kwargs) -> gpd.GeoDataFrame:
    """Extract shops from OSM data."""
    return extract_pois(source, tags={"shop": True}, **kwargs)