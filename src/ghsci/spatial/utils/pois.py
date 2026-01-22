"""
POI (Points of Interest) extraction utilities.

Provides source-specific functions to extract POIs from different data sources
(DuckDB, Overpass API, PBF files, GeoDataFrames) with flexible tag filtering.

Architecture Note:
    This module uses late imports for datasources to avoid circular dependencies.
    The dependency graph is:
        datasources/osmnx_loaders.py → utils/geometry.py (boundary normalization)
        utils/pois.py → datasources (load functions)

    Late imports inside functions (not at module level) break this cycle.
    Do NOT move these imports to module level without restructuring the architecture.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import geopandas as gpd
import pandas as pd
from shapely.wkb import loads as _wkb_loads

from ..storage import create as create_backend

logger = logging.getLogger(__name__)

# Public API
__all__ = [
    "extract_pois_from_duckdb",
    "extract_pois_from_overpass",
    "extract_pois_from_pbf",
    "extract_pois_from_geodataframe",
    "load_tags_from_csv",
]


def _resolve_tags(
    tags: dict[str, Any] | None = None, tags_file: str | None = None
) -> dict[str, Any]:
    """
    Resolve tags from multiple sources with clear precedence:
    1. Direct tags dict (highest priority)
    2. Custom tags_file CSV
    3. Config default CSV (lowest priority)

    Always validates the final dictionary.

    Args:
        tags: Direct dictionary of OSM tags
        tags_file: Path to CSV file with tag definitions

    Returns:
        Validated dictionary of OSM tags for filtering

    Raises:
        ValueError: If no tags provided or validation fails
        FileNotFoundError: If CSV file doesn't exist

    Examples:
        >>> # Direct dictionary (highest priority)
        >>> tags = _resolve_tags(tags={"amenity": "restaurant"})

        >>> # Custom CSV file
        >>> tags = _resolve_tags(tags_file="my_pois.csv")

        >>> # Config default (when both are None)
        >>> tags = _resolve_tags()  # Uses config.pois.file
    """
    # Priority 1: Direct tags dict
    if tags is not None:
        _validate_tag_dictionary(tags)
        return tags

    # Priority 2: Custom CSV file
    if tags_file is not None:
        tags_dict = load_tags_from_csv(tags_file)
        _validate_tag_dictionary(tags_dict)
        return tags_dict

    raise ValueError("No tags provided. Use tags=dict or tags_file=path.")


@lru_cache(maxsize=32)
def load_tags_from_csv(file_path: str) -> dict[str, Any]:
    """
    Load OSM tags from CSV file with caching.

    Expected CSV format:
    - Required columns: 'key', 'value'
    - key: OSM tag key (e.g., 'amenity', 'shop')
    - value: OSM tag value (e.g., 'restaurant', 'True', '[cafe,restaurant]')

    Args:
        file_path: Path to CSV file

    Returns:
        Dictionary mapping OSM keys to values

    Raises:
        ValueError: If CSV format is invalid
        FileNotFoundError: If file doesn't exist

    Examples:
        CSV content:
        ```
        key,value
        amenity,restaurant
        shop,True
        cuisine,[italian,pizza]
        ```

        Result: {"amenity": "restaurant", "shop": True, "cuisine": ["italian", "pizza"]}
    """
    if not file_path or not isinstance(file_path, str):
        raise ValueError("File path must be a non-empty string")

    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Tags file not found: {file_path}")

    if not file_path.lower().endswith(".csv"):
        raise ValueError(f"File must have .csv extension: {file_path}")

    try:
        df = pd.read_csv(file_path)

        # Check for required columns
        if "key" not in df.columns or "value" not in df.columns:
            raise ValueError(
                f"CSV file must have 'key' and 'value' columns. Found: {list(df.columns)}"
            )

        if df.empty:
            raise ValueError("CSV file is empty")

        # Convert to dictionary with smart value parsing
        tags = {}
        for idx, row in df.iterrows():
            if pd.isna(row["key"]) or str(row["key"]).strip() == "":
                raise ValueError(f"Row {idx + 1}: 'key' column cannot be empty")

            key = str(row["key"]).strip()
            value = _parse_csv_value(row["value"])

            # Handle multiple entries for same key
            if key in tags:
                # Convert to list and merge
                if isinstance(tags[key], list):
                    if isinstance(value, list):
                        tags[key].extend(value)
                    else:
                        tags[key].append(value)
                else:
                    if isinstance(value, list):
                        tags[key] = [tags[key]] + value
                    else:
                        tags[key] = [tags[key], value]
            else:
                tags[key] = value

        # Deduplicate list values
        for k, v in list(tags.items()):
            if isinstance(v, list):
                # Preserve order while deduping
                seen = set()
                deduped = []
                for item in v:
                    if item not in seen:
                        seen.add(item)
                        deduped.append(item)
                tags[k] = deduped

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


def _parse_csv_value(value):
    """Parse CSV value with smart type conversion."""
    if pd.isna(value) or value == "":
        return True  # Key exists (any value)
    elif isinstance(value, str):
        value = value.strip()
        if value.lower() == "true":
            return True
        elif value.lower() == "false":
            return False
        elif value.startswith("[") and value.endswith("]"):
            # Parse list values like "[restaurant, cafe]"
            items = [item.strip() for item in value[1:-1].split(",")]
            return [item for item in items if item]  # Remove empty items
        else:
            return value
    else:
        return value


def _validate_tag_dictionary(tags: dict[str, Any]) -> None:
    """Validate OSM tag dictionary format."""
    for key, value in tags.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"Invalid tag key: {key}. Keys must be non-empty strings")
        if value is not None and not isinstance(value, (str, bool, list, int, float)):
            raise ValueError(
                f"Invalid tag value for key '{key}': {value}. Values must be string, bool, list, number, or None"
            )


def extract_pois_from_duckdb(
    table_name: str = "osm_features",
    schema: str | None = None,
    db_url: str | None = None,
    tags: dict[str, Any] | None = None,
    tags_file: str | None = None,
    as_points: bool = True,
    **kwargs,
) -> gpd.GeoDataFrame:
    """
    Extract POIs from DuckDB table using SQL-based filtering.

    Args:
        table_name: Name of the DuckDB table containing OSM data (default: "osm_features")
        schema: Database schema name (optional, defaults to backend default)
        db_url: Optional DuckDB database URL
        tags: Direct dictionary of OSM tags for filtering
        tags_file: Path to CSV file with tag definitions
        as_points: Convert polygons to centroids if True
        **kwargs: Additional arguments passed to storage backend

    Returns:
        GeoDataFrame with filtered POI data

    Raises:
        ValueError: If table doesn't exist or tags are invalid
        RuntimeError: If DuckDB query fails

    Examples:
        >>> # Extract restaurants from default table (direct dict)
        >>> restaurants = extract_pois_from_duckdb(tags={"amenity": "restaurant"})

        >>> # Extract from custom table with schema and database
        >>> pois = extract_pois_from_duckdb(
        ...     "my_osm_data",
        ...     schema="turin_schema",
        ...     db_url="path/to/turin.db",
        ...     tags={"amenity": "restaurant"}
        ... )

        >>> # Extract using custom database URL only
        >>> pois = extract_pois_from_duckdb(
        ...     db_url="path/to/custom.db",
        ...     tags={"amenity": "restaurant"}
        ... )

        >>> # Extract using custom CSV file
        >>> pois = extract_pois_from_duckdb(tags_file="food_pois.csv")

        >>> # Extract using config default
        >>> pois = extract_pois_from_duckdb()  # Uses config.pois.file
    """
    resolved_tags = _resolve_tags(tags, tags_file)

    try:
        # Create backend with configuration
        backend_config = {}
        if db_url:
            backend_config["db_url"] = db_url
        if schema:
            backend_config["schema"] = schema

        backend = create_backend("duckdb", **backend_config)

        # Build SQL query with tag filtering
        query = _build_duckdb_query(table_name, resolved_tags, schema, **kwargs)

        # Execute query using backend's query method
        filtered_data = backend.query(table_name, query=query, schema=schema, **kwargs)

        if filtered_data.empty:
            logger.warning(
                f"No POIs found in DuckDB table '{table_name}' with tags: {resolved_tags}"
            )
            return gpd.GeoDataFrame(columns=["geometry"])

        # Convert to GeoDataFrame if needed
        if not isinstance(filtered_data, gpd.GeoDataFrame):
            df = filtered_data.copy()
            geometry_column = None
            for candidate in ["geometry", "geom", "wkb_geometry", "geometry_wkb"]:
                if candidate in df.columns:
                    geometry_column = candidate
                    break

            if geometry_column is not None:
                try:

                    def _to_geom(val):
                        if val is None or (isinstance(val, float) and pd.isna(val)):
                            return None
                        # Already a shapely geometry
                        if hasattr(val, "geom_type"):
                            return val
                        # memoryview/bytes/bytearray → WKB
                        if hasattr(val, "tobytes"):
                            try:
                                return _wkb_loads(bytes(val))
                            except Exception as e:
                                logger.debug(f"Failed to parse memoryview as WKB: {e}")
                                return None
                        if isinstance(val, (bytes, bytearray)):
                            try:
                                return _wkb_loads(val)
                            except Exception as e:
                                logger.debug(f"Failed to parse bytes as WKB: {e}")
                                return None
                        # HEX WKB string as fallback
                        if isinstance(val, str):
                            try:
                                return _wkb_loads(bytes.fromhex(val))
                            except Exception as e:
                                logger.debug(f"Failed to parse hex string as WKB: {e}")
                                return None
                        logger.debug(
                            f"Unrecognized geometry value type: {type(val).__name__}"
                        )
                        return None

                    geoms = df[geometry_column].apply(_to_geom)
                    if geometry_column != "geometry":
                        df = df.drop(columns=[geometry_column])
                    df["geometry"] = geoms
                    filtered_data = gpd.GeoDataFrame(
                        df, geometry="geometry", crs="EPSG:4326"
                    )
                except Exception:
                    logger.warning(
                        "Could not convert result to GeoDataFrame, returning DataFrame"
                    )
                    return df
            else:
                # No recognizable geometry column; return DataFrame
                logger.warning(
                    "No geometry column found in DuckDB result; returning DataFrame"
                )
                return df

        result = _convert_to_points(filtered_data) if as_points else filtered_data
        logger.info(f"Extracted {len(result)} POIs from DuckDB table '{table_name}'")
        return result

    except Exception as e:
        raise RuntimeError(
            f"Failed to extract POIs from DuckDB table '{table_name}': {e}"
        )


def extract_pois_from_overpass(
    place_or_bbox: str | tuple[float, float, float, float],
    tags: dict[str, Any] | None = None,
    tags_file: str | None = None,
    as_points: bool = True,
    **kwargs,
) -> gpd.GeoDataFrame:
    """
    Extract POIs from Overpass API using place name or bounding box.

    Args:
        place_or_bbox: Place name (e.g., "Turin, Italy") or bounding box (left, bottom, right, top)
        tags: Direct dictionary of OSM tags for filtering
        tags_file: Path to CSV file with tag definitions
        as_points: Convert polygons to centroids if True
        **kwargs: Additional arguments passed to OSMnx loader

    Returns:
        GeoDataFrame with filtered POI data

    Raises:
        ValueError: If place/bbox or tags are invalid
        RuntimeError: If Overpass API request fails

    Examples:
        >>> # Extract restaurants from place name (direct dict)
        >>> restaurants = extract_pois_from_overpass(
        ...     "Turin, Italy",
        ...     tags={"amenity": "restaurant"}
        ... )

        >>> # Extract from bounding box using CSV file
        >>> pois = extract_pois_from_overpass(
        ...     (7.5, 44.9, 7.6, 45.0),
        ...     tags_file="food_pois.csv"
        ... )

        >>> # Extract using config default
        >>> pois = extract_pois_from_overpass("Turin, Italy")  # Uses config.pois.file
    """
    resolved_tags = _resolve_tags(tags, tags_file)
    # Maintain compatibility with tests expecting positional argument
    geometry = None
    region = None
    bounds = None
    place = None
    if isinstance(place_or_bbox, tuple):
        bounds = place_or_bbox
        # Validate bbox to preserve ValueError semantics/messages from tests
        _validate_bbox(bounds)
    else:
        place = place_or_bbox
        if not isinstance(place, str) or not place.strip():
            # Preserve exact error behavior expected by tests
            raise ValueError("Place name cannot be empty")

    try:
        # Import here to avoid circular import
        from ..datasources.osmnx_loaders import load_osmnx_features

        # Delegate to loaders with unified boundary
        data = load_osmnx_features(
            tags=resolved_tags,
            geometry=geometry,
            region=region,
            bounds=bounds,
            place=place,
            crs=kwargs.get("crs"),
        )

        if data.empty:
            logger.warning("No POIs found in Overpass API for boundary with given tags")
            return gpd.GeoDataFrame(columns=["geometry"])

        result = _convert_to_points(data) if as_points else data
        logger.info(
            f"Extracted {len(result)} POIs from Overpass API for '{place_or_bbox}'"
        )
        return result

    except Exception as e:
        if "InsufficientResponseError" in str(
            type(e).__name__
        ) or "No matching features" in str(e):
            logger.warning(
                f"No POIs found in Overpass API for '{place_or_bbox}' with tags: {resolved_tags}"
            )
            return gpd.GeoDataFrame(columns=["geometry"])
        if isinstance(e, ValueError) and "Place name cannot be empty" in str(e):
            # Preserve original ValueError expectation from tests
            raise
        else:
            raise RuntimeError(
                f"Failed to extract POIs from Overpass API for '{place_or_bbox}': {e}"
            )


def extract_pois(
    *,
    geometry: str | Path | gpd.GeoDataFrame | None = None,
    place: str | None = None,
    region: object | None = None,
    bounds: tuple[float, float, float, float] | None = None,
    crs: str | int | None = None,
    tags: dict[str, Any] | None = None,
    tags_file: str | None = None,
    as_points: bool = True,
    timeout: int | None = None,
    retries: int | None = None,
    **kwargs: Any,
) -> gpd.GeoDataFrame:
    """Unified-boundary POI extraction via normalized boundary/OSMnx features.
    Normalizes boundary using normalize_geometry_input and delegates to load_osmnx_features.
    """
    resolved_tags = _resolve_tags(tags, tags_file)

    # Pass timeout/retries to loaders via kwargs if provided
    loader_kwargs: dict[str, Any] = dict(kwargs)
    if timeout is not None:
        loader_kwargs["timeout"] = timeout
    if retries is not None:
        loader_kwargs["retries"] = retries

    try:
        # Import here to avoid circular import
        from ..datasources.osmnx_loaders import load_osmnx_features

        gdf = load_osmnx_features(
            geometry=geometry,
            place=place,
            region=region,
            bounds=bounds,
            crs=crs,
            tags=resolved_tags,
            **loader_kwargs,
        )

        if gdf.empty:
            return gpd.GeoDataFrame(columns=["geometry"])

        return _convert_to_points(gdf) if as_points else gdf
    except Exception as e:
        # Mirror error semantics of extract_pois_from_overpass for consistency
        if isinstance(e, ValueError):
            raise
        raise RuntimeError(f"Failed to extract POIs: {e}")


def extract_pois_from_pbf(
    pbf_file_path: str,
    tags: dict[str, Any] | None = None,
    tags_file: str | None = None,
    as_points: bool = True,
    **kwargs,
) -> gpd.GeoDataFrame:
    """
    Extract POIs from local PBF file.

    Args:
        pbf_file_path: Path to PBF file
        tags: Direct dictionary of OSM tags for filtering
        tags_file: Path to CSV file with tag definitions
        as_points: Convert polygons to centroids if True
        **kwargs: Additional arguments passed to PBF loader

    Returns:
        GeoDataFrame with filtered POI data

    Raises:
        FileNotFoundError: If PBF file doesn't exist
        ValueError: If tags are invalid
        RuntimeError: If PBF loading fails

    Examples:
        >>> # Extract restaurants from PBF file (direct dict)
        >>> restaurants = extract_pois_from_pbf(
        ...     "data/monaco.osm.pbf",
        ...     tags={"amenity": "restaurant"}
        ... )

        >>> # Extract shops from PBF with CSV file
        >>> shops = extract_pois_from_pbf(
        ...     "data/city.osm.pbf",
        ...     tags_file="shop_definitions.csv"
        ... )

        >>> # Extract using config default
        >>> pois = extract_pois_from_pbf("data/city.osm.pbf")  # Uses config.pois.file
    """
    if not pbf_file_path.lower().endswith(".pbf"):
        raise ValueError(f"Expected PBF file, got: {pbf_file_path}")

    if not os.path.exists(pbf_file_path):
        raise FileNotFoundError(f"PBF file not found: {pbf_file_path}")

    resolved_tags = _resolve_tags(tags, tags_file)

    try:
        # Import here to avoid circular import
        from ..datasources import load

        # Load PBF data using existing loader
        data = load(pbf_file_path, format="pbf", **kwargs)

        if data.empty:
            logger.warning(f"No data found in PBF file: {pbf_file_path}")
            return gpd.GeoDataFrame(columns=["geometry"])

        # Use storage module for filtering
        backend = create_backend("memory")
        filtered_data = backend.filter_by_tags(data, resolved_tags, logic="OR")

        if filtered_data.empty:
            logger.warning(
                f"No POIs found in PBF file '{pbf_file_path}' with tags: {resolved_tags}"
            )
            return gpd.GeoDataFrame(columns=["geometry"])

        result = _convert_to_points(filtered_data) if as_points else filtered_data
        logger.info(f"Extracted {len(result)} POIs from PBF file '{pbf_file_path}'")
        return result

    except Exception as e:
        raise RuntimeError(
            f"Failed to extract POIs from PBF file '{pbf_file_path}': {e}"
        )


def extract_pois_from_geodataframe(
    gdf: gpd.GeoDataFrame,
    tags: dict[str, Any] | None = None,
    tags_file: str | None = None,
    as_points: bool = True,
    **kwargs,
) -> gpd.GeoDataFrame:
    """
    Extract POIs from existing GeoDataFrame.

    Args:
        gdf: GeoDataFrame containing OSM data with tag columns
        tags: Direct dictionary of OSM tags for filtering
        tags_file: Path to CSV file with tag definitions
        as_points: Convert polygons to centroids if True
        **kwargs: Additional arguments (unused)

    Returns:
        GeoDataFrame with filtered POI data

    Raises:
        ValueError: If GeoDataFrame is empty or tags are invalid

    Examples:
        >>> # Filter existing GeoDataFrame (direct dict)
        >>> restaurants = extract_pois_from_geodataframe(
        ...     osm_data,
        ...     tags={"amenity": "restaurant"}
        ... )

        >>> # Filter using CSV file
        >>> pois = extract_pois_from_geodataframe(
        ...     osm_data,
        ...     tags_file="poi_definitions.csv"
        ... )

        >>> # Filter using config default
        >>> pois = extract_pois_from_geodataframe(osm_data)  # Uses config.pois.file
    """
    if not isinstance(gdf, gpd.GeoDataFrame):
        raise ValueError(f"Expected GeoDataFrame, got: {type(gdf)}")

    if gdf.empty:
        return gpd.GeoDataFrame(columns=["geometry"], crs=gdf.crs)

    resolved_tags = _resolve_tags(tags, tags_file)

    try:
        # Filter data directly using pandas operations
        filtered_data = _filter_by_tags(gdf, resolved_tags)

        if filtered_data.empty:
            logger.warning(f"No POIs found in GeoDataFrame with tags: {resolved_tags}")
            return gpd.GeoDataFrame(columns=["geometry"], crs=gdf.crs)

        result = _convert_to_points(filtered_data) if as_points else filtered_data
        logger.info(f"Extracted {len(result)} POIs from GeoDataFrame")
        return result

    except Exception as e:
        raise RuntimeError(f"Failed to extract POIs from GeoDataFrame: {e}")


def _convert_to_points(data: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Convert geometries to points (centroids for polygons)."""
    if data.empty:
        return data

    # Create centroids for polygon geometries
    points = data.copy()
    points.geometry = data.geometry.apply(
        lambda geom: geom.centroid if geom and hasattr(geom, "centroid") else geom
    )

    # Filter out null geometries
    points = points[points.geometry.notna()]

    return points


def _build_duckdb_query(
    table_name: str, tags: dict[str, Any], schema: str | None = None, **kwargs
) -> str:
    """
    Build SQL query for DuckDB with tag filtering.

    Args:
        table_name: Name of the table to query
        tags: Dictionary of OSM tags to filter by
        schema: Database schema name
        **kwargs: Additional query parameters

    Returns:
        SQL query string
    """
    # Build table reference
    schema_name = schema or "public"
    table_ref = f'"{schema_name}"."{table_name}"'

    # Start with basic SELECT
    query_parts = [f"SELECT * FROM {table_ref}"]

    # Add WHERE clause for tag filtering
    if tags:
        conditions = []

        for key, value in tags.items():
            # Sanitize column name
            safe_key = f'"{key}"'

            if isinstance(value, list):
                # Multiple values for same key (OR within key)
                placeholders = ", ".join(["?" for _ in value])
                conditions.append(f"{safe_key} IN ({placeholders})")
            elif isinstance(value, bool):
                # Boolean value (key exists)
                if value:
                    conditions.append(f"{safe_key} IS NOT NULL AND {safe_key} != ''")
                else:
                    conditions.append(f"{safe_key} IS NULL OR {safe_key} = ''")
            else:
                # Single value
                conditions.append(f"{safe_key} = ?")

        if conditions:
            # Combine all conditions with OR logic
            where_clause = " OR ".join(conditions)
            query_parts.append(f"WHERE {where_clause}")

    # Add additional clauses from kwargs
    if "order_by" in kwargs:
        order_by = kwargs["order_by"]
        direction = kwargs.get("direction", "ASC").upper()
        if direction not in ["ASC", "DESC"]:
            direction = "ASC"
        query_parts.append(f'ORDER BY "{order_by}" {direction}')

    if "limit" in kwargs:
        try:
            limit_val = int(kwargs["limit"])
            if limit_val > 0:
                query_parts.append(f"LIMIT {limit_val}")
        except (ValueError, TypeError):
            pass

    return " ".join(query_parts)


def _filter_by_tags(gdf: gpd.GeoDataFrame, tags: dict[str, Any]) -> gpd.GeoDataFrame:
    """
    Filter GeoDataFrame by OSM tags using OR logic.

    Args:
        gdf: GeoDataFrame with OSM data
        tags: Dictionary of OSM tags to filter by

    Returns:
        Filtered GeoDataFrame
    """
    if gdf.empty or not tags:
        return gdf

    # Build filter conditions for each tag
    conditions = []

    for key, value in tags.items():
        if key not in gdf.columns:
            continue

        if isinstance(value, list):
            # Multiple values for same key (OR within key)
            key_condition = gdf[key].isin(value)
        elif isinstance(value, bool):
            # Boolean value (key exists)
            if value:
                key_condition = gdf[key].notna() & (gdf[key] != "")
            else:
                key_condition = gdf[key].isna() | (gdf[key] == "")
        else:
            # Single value
            key_condition = gdf[key] == value

        conditions.append(key_condition)

    if not conditions:
        return gdf

    # Combine all conditions with OR logic
    combined_condition = conditions[0]
    for condition in conditions[1:]:
        combined_condition = combined_condition | condition

    return gdf[combined_condition]


def _validate_bbox(bounds: tuple[float, float, float, float]) -> None:
    """
    Validate bounding box coordinates.

    Args:
        bounds: Bounding box as (left, bottom, right, top)

    Raises:
        ValueError: If coordinates are invalid
    """
    if len(bounds) != 4:
        raise ValueError(
            f"Bounding box must have exactly 4 coordinates, got {len(bounds)}"
        )

    if not all(isinstance(x, (int, float)) for x in bounds):
        raise ValueError("All bounding box coordinates must be numbers")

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
