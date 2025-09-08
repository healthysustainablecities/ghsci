"""Feature processing utilities for vector tiles.

This module handles the processing of geospatial features for vector tile generation:
- Vectorized feature processing for performance
- Geometry simplification based on zoom level
- Spatial clipping and filtering
- MVT encoding and layer creation
"""

from typing import Any, Dict, List, Optional, Tuple, cast

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from .dependencies import require_mvt
from .utils import simplify_by_zoom


def process_features_vectorized(gdf: gpd.GeoDataFrame) -> List[Dict[str, Any]]:
    """Process features using vectorized operations for maximum performance."""
    if gdf.empty:
        return []

    # Pre-filter valid geometries
    valid_mask = ~(gdf.geometry.is_empty | gdf.geometry.isnull())
    valid_geodataframe = gdf.loc[valid_mask]

    if valid_geodataframe.empty:
        return []

    # Extract geometries as a list (faster than iterating)
    geometries = valid_geodataframe.geometry.tolist()

    # Process properties in a vectorized way
    geom_col = str(valid_geodataframe.geometry.name)
    property_columns = [c for c in valid_geodataframe.columns if c != geom_col]

    if not property_columns:
        return [{"geometry": geom, "properties": {}} for geom in geometries]

    # Use efficient pandas operations for property processing
    props_df = valid_geodataframe[property_columns].copy()

    # More robust vectorized type conversion and cleaning
    for col in props_df.columns:
        dtype = props_df[col].dtype
        if pd.api.types.is_numeric_dtype(dtype):
            # Replace inf/-inf with NaN for JSON compatibility
            props_df[col] = props_df[col].replace([np.inf, -np.inf], np.nan)
            # If it's an integer column with NaNs, it will be float.
            # No further action needed as NaNs are handled later.
        elif not pd.api.types.is_string_dtype(dtype) and not pd.api.types.is_bool_dtype(
            dtype
        ):
            # Convert other types to string as a robust fallback
            props_df[col] = props_df[col].astype(str)

    # Convert to records efficiently - this is much faster than iterrows
    properties_list = props_df.to_dict("records")

    # Build features list using a list comprehension for efficiency
    # pd.notna() correctly handles None, np.nan, pd.NA, etc.
    features = [
        {
            "geometry": geom,
            "properties": {k: v for k, v in props.items() if pd.notna(v)},
        }
        for geom, props in zip(geometries, properties_list)
    ]

    return features


def clip_geodataframe_to_bounding_box(
    gdf: gpd.GeoDataFrame,
    bounding_box: Tuple[float, float, float, float],
    buffer_percent: float = 0.05,
) -> gpd.GeoDataFrame:
    """Clip GeoDataFrame to bounding box with optional buffer."""
    if gdf.empty:
        return gdf

    west, south, east, north = bounding_box
    width = east - west
    height = north - south

    # Create buffered clipping box
    clipping_box = box(
        west - width * buffer_percent,
        south - height * buffer_percent,
        east + width * buffer_percent,
        north + height * buffer_percent,
    )

    try:
        return gpd.clip(gdf, clipping_box)
    except Exception:
        # Clipping can fail on invalid geometries, return original
        return gdf


def filter_by_spatial_index_intersection(
    gdf: gpd.GeoDataFrame, bounding_box_geometry: BaseGeometry
) -> gpd.GeoDataFrame:
    """Filter GeoDataFrame using spatial index for performance."""
    try:
        if getattr(gdf, "sindex", None) is not None:
            possible_matches_indices = list(
                gdf.sindex.intersection(bounding_box_geometry.bounds)
            )
            # Ensure indices are standard Python integers
            gdf = gdf.iloc[[int(i) for i in possible_matches_indices]]
    except Exception:
        pass  # sindex not available or failed

    # Final intersection filter
    return gdf[gdf.intersects(bounding_box_geometry)]


def encode_mapbox_vector_tile_layer(
    features: List[Dict[str, Any]],
    layer_name: str,
    bounds: Tuple[float, float, float, float],
    extents: int = 4096,
) -> bytes:
    """Encode features as Mapbox Vector Tile."""
    mvt = require_mvt()

    layer_specification = {"name": layer_name, "features": features}

    # Use robust invalid geometry handler if available
    default_options = {
        "quantize_bounds": bounds,
        "extents": extents,
    }

    try:
        invalid_handler = getattr(mvt, "encoder").on_invalid_geometry_make_valid
        if invalid_handler:
            default_options["on_invalid_geometry"] = invalid_handler
    except Exception:
        pass

    return mvt.encode(layer_specification, default_options=default_options)


def process_features_for_vector_tile(
    gdf: gpd.GeoDataFrame,
    tile_bounds: Tuple[float, float, float, float],
    zoom: int,
    attributes_to_keep: Optional[List[str]] = None,
    max_features: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Complete feature processing pipeline for tile generation."""
    if gdf.empty:
        return []

    # 1. Clip to tile bounds with buffer
    gdf = clip_geodataframe_to_bounding_box(gdf, tile_bounds)

    if gdf.empty:
        return []

    # 2. Simplify geometries based on zoom
    gdf = simplify_by_zoom(gdf, zoom)

    # 3. Limit features if specified
    if max_features and len(gdf) > max_features:
        gdf = gdf.head(max_features)

    # 4. Process features
    return process_features_vectorized(gdf)
