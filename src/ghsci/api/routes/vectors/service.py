"""Service layer for vector tile operations.

This module provides the core business logic for:
- Asynchronous vector tile generation
- GeoJSON data processing
- Spatial filtering and column selection
- Caching and ETag handling
- Thread pool management for I/O operations
"""

import asyncio
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import geopandas as gpd
from fastapi import HTTPException
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry

from ghsci.settings import settings

from .cache import cache_tile, get_cached_tile
from .features import encode_mapbox_vector_tile_layer, process_features_for_vector_tile
from .helpers import (
    create_bounds_headers,
    create_geojson_headers,
    create_tile_headers,
    generate_cache_key,
    generate_etag,
    get_configured_thread_pool_executor,
)
from .readers import get_vector_bounds, read_vector_with_bbox
from .utils import (
    clean_geodataframe_data,
    etag_matches,
    resolve_and_validate_path,
    select_attributes,
    simplify_by_zoom,
    tile_coordinates_to_lonlat_bounds,
    validate_zoom_level,
)

logger = logging.getLogger(__name__)


class VectorTileService:
    """Service for handling vector tile operations."""

    def __init__(self):
        self.executor = get_configured_thread_pool_executor()

    async def get_mapbox_vector_tile_async(
        self,
        zoom: int,
        tile_x: int,
        tile_y: int,
        path: str,
        layer: Optional[str] = None,
        crs: str = "EPSG:4326",
        attributes_to_keep: Optional[List[str]] = None,
        if_none_match: Optional[str] = None,
    ) -> Tuple[bytes, Dict[str, str]]:
        """Get MVT tile asynchronously."""
        validate_zoom_level(zoom)

        resolved_path = resolve_and_validate_path(path)
        west, south, east, north = tile_coordinates_to_lonlat_bounds(
            zoom, tile_x, tile_y
        )

        cache_key = generate_cache_key(
            resolved_path,
            zoom,
            tile_x,
            tile_y,
            layer or "",
            crs,
            attributes_to_keep or "",
        )
        etag = generate_etag(cache_key)

        if etag_matches(if_none_match, etag):
            logger.debug(
                f"Tile request not modified - zoom={zoom}, tile_x={tile_x}, tile_y={tile_y}, path={resolved_path.name}"
            )
            raise HTTPException(status_code=304, headers={"ETag": f'"{etag}"'})

        cached_tile = get_cached_tile(cache_key)
        if cached_tile is not None:
            headers = create_tile_headers(etag)
            headers["X-Cache"] = "HIT"
            logger.info(
                f"Tile served from cache - zoom={zoom}, tile_x={tile_x}, tile_y={tile_y}, size_kb={round(len(cached_tile) / 1024, 2)}"
            )
            return cached_tile, headers

        loop = asyncio.get_event_loop()
        tile_data = await loop.run_in_executor(
            self.executor,
            self._generate_mapbox_vector_tile,
            resolved_path,
            zoom,
            tile_x,
            tile_y,
            west,
            south,
            east,
            north,
            layer,
            crs,
            attributes_to_keep,
        )

        cache_tile(cache_key, tile_data)
        logger.debug(
            f"Tile cache miss - generated new tile for zoom={zoom}, tile_x={tile_x}, tile_y={tile_y}"
        )

        headers = create_tile_headers(etag)
        headers["X-Cache"] = "MISS"
        return tile_data, headers

    def _generate_mapbox_vector_tile(
        self,
        resolved_path: Path,
        zoom: int,
        tile_x: int,
        tile_y: int,
        west: float,
        south: float,
        east: float,
        north: float,
        layer: Optional[str],
        crs: str,
        attributes_to_keep: Optional[List[str]],
    ) -> bytes:
        """Generate MVT tile data (runs in thread pool)."""
        # Read data with bbox filtering and column selection
        gdf = read_vector_with_bbox(
            str(resolved_path), (west, south, east, north), crs, attributes_to_keep
        )

        if gdf.empty:
            # Return empty tile
            empty_features = []
            return encode_mapbox_vector_tile_layer(
                empty_features, layer or "layer", (west, south, east, north)
            )

        # Ensure CRS is WGS84 for MVT
        if str(gdf.crs) != "EPSG:4326":
            gdf = gdf.to_crs("EPSG:4326")

        # Apply spatial filtering with bbox
        bbox_geom = box(west, south, east, north)
        gdf = gdf[gdf.intersects(bbox_geom)]

        if gdf.empty:
            empty_features = []
            return encode_mapbox_vector_tile_layer(
                empty_features, layer or "layer", (west, south, east, north)
            )

        # Clean and process data
        gdf = clean_geodataframe_data(gdf)

        # Calculate simplification based on feature count
        max_features = getattr(settings.core, "vector_tile_max_features", 50000)
        target_zoom = zoom
        if len(gdf) > max_features:
            target_zoom = max(
                getattr(settings.core, "vector_tile_minzoom", 0), zoom - 1
            )

        # Apply simplification
        gdf = simplify_by_zoom(gdf, target_zoom)

        # Cap features
        if len(gdf) > max_features:
            gdf = gdf.head(max_features)

        # Process features
        features = process_features_for_vector_tile(
            gdf, (west, south, east, north), zoom, attributes_to_keep, max_features
        )

        # Debug logging for column filtering verification
        if attributes_to_keep and len(features) > 0:
            sample_feature = features[0]
            available_props = set(sample_feature.get("properties", {}).keys())
            requested_props = set(attributes_to_keep)
            logger.info(
                f"MVT Tile z={zoom} x={tile_x} y={tile_y}: requested {len(requested_props)} cols {sorted(requested_props)}, got {len(available_props)} cols {sorted(available_props)}"
            )

        # Encode as MVT
        tile_data = encode_mapbox_vector_tile_layer(
            features, layer or "layer", (west, south, east, north)
        )

        # Log tile size for performance monitoring
        tile_size_kb = len(tile_data) / 1024
        logger.debug(
            f"MVT Tile z={zoom} x={tile_x} y={tile_y}: {len(features)} features, {tile_size_kb:.1f} KB"
        )

        return tile_data

    async def get_geojson_async(
        self,
        path: str,
        west: Optional[float] = None,
        south: Optional[float] = None,
        east: Optional[float] = None,
        north: Optional[float] = None,
        crs: str = "EPSG:4326",
        limit: Optional[int] = None,
        attributes_to_keep: Optional[List[str]] = None,
        if_none_match: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """Get GeoJSON data asynchronously."""
        resolved_path = resolve_and_validate_path(path)

        cache_key = generate_cache_key(
            resolved_path,
            west,
            south,
            east,
            north,
            crs,
            limit or "",
            attributes_to_keep or "",
        )
        etag = generate_etag(cache_key)

        if etag_matches(if_none_match, etag):
            raise HTTPException(status_code=304, headers={"ETag": f'"{etag}"'})

        loop = asyncio.get_event_loop()
        geojson_data = await loop.run_in_executor(
            self.executor,
            self._generate_geojson,
            resolved_path,
            west,
            south,
            east,
            north,
            crs,
            limit,
            attributes_to_keep,
        )

        headers = create_geojson_headers(etag)
        return geojson_data, headers

    def _generate_geojson(
        self,
        resolved_path: Path,
        west: Optional[float],
        south: Optional[float],
        east: Optional[float],
        north: Optional[float],
        crs: str,
        limit: Optional[int],
        attributes_to_keep: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Generate GeoJSON data (runs in thread pool)."""
        # Read data with bbox filtering and column selection if provided
        if all(v is not None for v in (west, south, east, north)):
            # All bbox values are provided - read with bbox filtering and column selection
            assert (
                west is not None
                and south is not None
                and east is not None
                and north is not None
            )
            gdf = read_vector_with_bbox(
                str(resolved_path), (west, south, east, north), crs, attributes_to_keep
            )
        else:
            from .readers import read_vector

            gdf = read_vector(str(resolved_path), attributes_to_keep)

        if gdf.empty:
            return {"type": "FeatureCollection", "features": []}

        # Reproject to target CRS if needed
        if str(gdf.crs) != crs:
            gdf = gdf.to_crs(crs)

        # Apply limit
        if limit and len(gdf) > limit:
            gdf = gdf.iloc[:limit]

        # Clean data
        gdf = clean_geodataframe_data(gdf)

        # Convert to GeoJSON
        geojson_str = gdf.to_json(na="null")
        return json.loads(geojson_str)

    async def get_bounds_async(
        self, path: str, crs: str = "EPSG:4326", if_none_match: Optional[str] = None
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """Get bounds asynchronously."""
        resolved_path = resolve_and_validate_path(path)

        cache_key = generate_cache_key(resolved_path, crs)
        etag = generate_etag(cache_key)

        if etag_matches(if_none_match, etag):
            raise HTTPException(status_code=304, headers={"ETag": f'"{etag}"'})

        loop = asyncio.get_event_loop()
        bounds = await loop.run_in_executor(
            self.executor, get_vector_bounds, str(resolved_path), crs
        )

        west, south, east, north = bounds
        response_data = {"west": west, "south": south, "east": east, "north": north}

        headers = create_bounds_headers(etag)
        return response_data, headers


# Global service instance
vector_tile_service = VectorTileService()
