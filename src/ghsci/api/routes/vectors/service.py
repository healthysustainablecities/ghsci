"""Service layer for vector tile operations.

This module provides the core business logic for:
- Asynchronous vector tile generation
- GeoJSON data processing
- Spatial filtering and column selection
- Caching and ETag handling
- Thread pool management for I/O operations
"""

import asyncio
import json
import logging
import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import mercantile
from fastapi import HTTPException

from .utils import create_empty_mvt_tile

_DUCKDB_AVAILABLE = False
with suppress(Exception):
    import duckdb  # type: ignore

    _DUCKDB_AVAILABLE = True

import ghsci.settings as settings_mod
from ghsci.api.models import (
    BoundsResponse,
    DatasetMetadata,
    StatisticsResponse,
    VectorInfo,
)
from ghsci.cache.unified import get_namespace_cache

from .helpers import (
    create_bounds_headers,
    create_geojson_headers,
    create_tile_headers,
    generate_cache_key,
    generate_etag,
    get_configured_thread_pool_executor,
)
from .readers import get_parquet_geo_info, get_vector_bounds, read_vector_with_bbox
from .utils import clean_geodataframe_data, etag_matches, resolve_and_validate_path

logger = logging.getLogger(__name__)


class VectorTileService:
    """Service for handling vector tile operations."""

    # Thread-local storage for DuckDB connections (one per worker thread)
    _thread_local = threading.local()

    def __init__(self):
        self.executor = get_configured_thread_pool_executor()
        # Consolidated vector cache (memory only for tiles)
        self.cache = get_namespace_cache("tile_vector")

    async def get_mapbox_vector_tile_async(
        self,
        zoom: int,
        tile_x: int,
        tile_y: int,
        path: str,
        layer: Optional[str] = None,
        crs: str = "EPSG:4326",
        if_none_match: Optional[str] = None,
        no_cache: bool = False,
    ) -> Tuple[bytes, Dict[str, str]]:
        """Get MVT tile asynchronously using DuckDB."""
        try:
            resolved_path = resolve_and_validate_path(path)
        except HTTPException:
            # Re-raise HTTP exceptions (validation errors, 404, 403, etc.)
            raise
        except Exception as e:
            # For other exceptions during validation, return empty tile
            logger.error(
                f"Path/zoom validation failed z={zoom} path={path}: {e}", exc_info=True
            )
            return create_empty_mvt_tile(zoom, tile_x, tile_y, layer or "layer"), {
                "Content-Type": "application/vnd.mapbox-vector-tile",
                "X-Cache": "BYPASS",
                "X-Empty-Tile": "true",
                "X-Error": type(e).__name__,
            }

        try:
            cache_key = generate_cache_key(
                resolved_path, zoom, tile_x, tile_y, layer or "", crs
            )
            etag = generate_etag(cache_key)

            # Check ETag
            if not no_cache and etag_matches(if_none_match, etag):
                headers = create_tile_headers(etag)
                # 304 responses should include cache headers and Vary for correctness
                raise HTTPException(status_code=304, headers=headers)

            # Check cache
            cached_tile = None if no_cache else self.cache.peek_memory(cache_key)
            if cached_tile:
                return cached_tile, {**create_tile_headers(etag), "X-Cache": "HIT"}

            # Generate tile
            loop = asyncio.get_event_loop()
            tile_data, engine = await loop.run_in_executor(
                self.executor,
                self._generate_mvt_tile,
                resolved_path,
                zoom,
                tile_x,
                tile_y,
                layer,
            )

            headers = create_tile_headers(etag)
            headers["X-Engine"] = engine

            if no_cache:
                headers["X-Cache"] = "BYPASS"
                headers["Cache-Control"] = "no-store"
            else:
                self.cache.set_memory(cache_key, tile_data)
                headers["X-Cache"] = "MISS"

            return tile_data, headers

        except HTTPException:
            # Re-raise HTTP exceptions (304, etc.)
            raise
        except Exception as e:
            logger.error(
                f"Tile generation failed z={zoom} x={tile_x} y={tile_y}: {e}",
                exc_info=True,
            )

            # Return empty tile without caching
            try:
                etag = generate_etag(
                    generate_cache_key(
                        resolved_path, zoom, tile_x, tile_y, layer or "", crs
                    )
                )
                headers = {
                    **create_tile_headers(etag),
                    "X-Cache": "BYPASS",
                    "X-Empty-Tile": "true",
                    "X-Error": type(e).__name__,
                }
            except Exception:
                headers = {
                    "Content-Type": "application/vnd.mapbox-vector-tile",
                    "X-Cache": "BYPASS",
                    "X-Empty-Tile": "true",
                    "X-Error": type(e).__name__,
                }

            return (
                create_empty_mvt_tile(zoom, tile_x, tile_y, layer or "layer"),
                headers,
            )

    def _get_thread_local_conn(self):
        """Get or create thread-local DuckDB connection.

        Each worker thread gets its own persistent connection, eliminating
        per-request connection overhead. This follows DuckDB's official
        recommendation for concurrent thread access.
        """
        if not _DUCKDB_AVAILABLE:
            raise RuntimeError("DuckDB is not available")

        if not hasattr(self._thread_local, "conn"):
            conn = duckdb.connect()
            conn.execute("LOAD spatial;")

            # Configure threads once per connection
            try:
                threads = int(
                    getattr(settings_mod.get_settings().core, "duckdb_threads", 0)
                    or os.environ.get("DUCKDB_THREADS", 0)
                )
            except Exception:
                threads = 0
            if not threads or threads <= 0:
                with suppress(Exception):
                    threads = multiprocessing.cpu_count()
            with suppress(Exception):
                conn.execute(f"PRAGMA threads={max(1, int(threads))};")

            self._thread_local.conn = conn
            logger.debug(
                f"Created thread-local DuckDB connection for thread {threading.current_thread().name}"
            )

        return self._thread_local.conn

    def _generate_mvt_tile(
        self,
        resolved_path: Path,
        zoom: int,
        tile_x: int,
        tile_y: int,
        layer: Optional[str],
    ) -> Tuple[bytes, str]:
        """Generate MVT tile data using DuckDB (runs in thread pool).

        Wrapper that validates inputs, coordinates tile generation, and handles errors.
        Returns a tuple of (tile_bytes, engine_name) where engine_name is 'duckdb'.
        """
        try:
            logger.info(
                f"Starting tile generation: z={zoom}, x={tile_x}, y={tile_y}, path={resolved_path.name}"
            )

            # DuckDB Spatial MVT generation - required, no fallback
            if not _DUCKDB_AVAILABLE:
                raise RuntimeError(
                    "DuckDB is required for tile generation but is not available"
                )

            # Only support Parquet files for now
            if resolved_path.suffix.lower() != ".parquet":
                raise ValueError(
                    f"Unsupported file format: {resolved_path.suffix}. Only .parquet files are supported for tile generation."
                )

            mvt = self._generate_mvt_duckdb(
                resolved_path=resolved_path,
                zoom=zoom,
                x=tile_x,
                y=tile_y,
                layer_name=layer or "layer",
            )

            logger.info(
                "MVT: using DuckDB Spatial for parquet '%s' (z=%d x=%d y=%d)",
                resolved_path.name,
                zoom,
                tile_x,
                tile_y,
            )
            return mvt, "duckdb"

        except Exception as e:
            logger.error(
                f"Error generating vector tile z={zoom} x={tile_x} y={tile_y}: {str(e)}"
            )
            logger.error(f"Error type: {type(e).__name__}")
            import traceback

            logger.error(f"Traceback: {traceback.format_exc()}")

            # Return empty tile instead of crashing
            logger.warning(f"Returning empty tile due to error: {str(e)}")
            return (
                create_empty_mvt_tile(zoom, tile_x, tile_y, layer or "layer"),
                "duckdb",
            )

    def _generate_mvt_duckdb(
        self, resolved_path: Path, zoom: int, x: int, y: int, layer_name: str
    ) -> bytes:
        """Generate MVT tile using DuckDB Spatial.

        Core implementation that executes DuckDB SQL to generate Mapbox Vector Tiles.
        Uses thread-local DuckDB connection for optimal performance in ThreadPoolExecutor.
        Based on the fast-geoparquet-features reference implementation.

        Returns bytes (empty tile on error) - never None.
        """

        logger.info("--------------------------------")
        logger.info(
            f"Generating MVT tile with DuckDB for z={zoom}, x={x}, y={y}, layer={layer_name}, resolved_path={resolved_path}"
        )
        logger.info(
            "--------------------------------------------------------------------------------------------------------------------------------"
        )

        SQL_MVT_DUCKDB = """
            WITH env3857 AS (
            SELECT ST_TileEnvelope(?, ?, ?) AS e3857
            ),
            env4326 AS (
            -- transform the tile bbox to your data CRS (4326)
            SELECT ST_FlipCoordinates(ST_Transform(e3857, 'EPSG:3857','EPSG:4326')) AS e4326 FROM env3857
            ),
            src AS (
            SELECT geometry
            FROM read_parquet(?)
            WHERE ST_IsValid(geometry)
                AND ST_Intersects(geometry, (SELECT e4326 FROM env4326))
            ),
            vtgeom AS (
            -- 4) Move features to 3857, then map them into tile pixel space
            SELECT
                ST_AsMVTGeom(
                ST_Transform(ST_FlipCoordinates(geometry), 'EPSG:4326','EPSG:3857'), -- geom in 3857
                (SELECT ST_Extent(e3857) FROM env3857)
                ) AS geom
            FROM src
            -- Drop geometries that end up empty after clipping
            WHERE geom IS NOT NULL
            )
            SELECT ST_AsMVT(vtgeom, ?) AS mvt
            FROM vtgeom;
        """

        conn = self._get_thread_local_conn()
        row = conn.execute(
            SQL_MVT_DUCKDB, [zoom, x, y, str(resolved_path), layer_name]
        ).fetchone()

        # Handle empty result or None
        if not row or len(row) == 0 or row[0] is None:
            # Return empty tile for tiles with no features
            logger.info(
                f"Empty result for z={zoom}, x={x}, y={y}, layer={layer_name}, resolved_path={resolved_path}"
            )
            return create_empty_mvt_tile(zoom, x, y, layer_name)
        try:
            logger.debug(f"Row: {row}")

            mvt_blob = row[0]
            blob_bytes = bytes(mvt_blob)

            if len(blob_bytes) == 0:
                logger.info(
                    f"Empty MVT blob for z={zoom}, x={x}, y={y}, layer={layer_name}, resolved_path={resolved_path}"
                )
                return create_empty_mvt_tile(zoom, x, y, layer_name)

            return blob_bytes
        except Exception as e:
            logger.info(f"DuckDB returned unsupported MVT type: {type(mvt_blob)}: {e}")
            logger.info(
                f"Empty result for z={zoom}, x={x}, y={y}, layer={layer_name}, resolved_path={resolved_path}"
            )
            return create_empty_mvt_tile(zoom, x, y, layer_name)

    async def get_geojson_async(
        self,
        path: str,
        west: Optional[float] = None,
        south: Optional[float] = None,
        east: Optional[float] = None,
        north: Optional[float] = None,
        crs: str = "EPSG:4326",
        limit: Optional[int] = None,
        if_none_match: Optional[str] = None,
        no_cache: bool = False,
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """Get GeoJSON data asynchronously."""
        resolved_path = resolve_and_validate_path(path)

        cache_key = generate_cache_key(
            resolved_path, west, south, east, north, crs, limit or ""
        )
        etag = generate_etag(cache_key)

        if (not no_cache) and etag_matches(if_none_match, etag):
            headers = create_geojson_headers(etag)
            raise HTTPException(status_code=304, headers=headers)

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
        )

        headers = create_geojson_headers(etag)
        if no_cache:
            headers["X-Cache"] = "BYPASS"
            headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            headers["Pragma"] = "no-cache"
            headers["Expires"] = "0"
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
                str(resolved_path), (west, south, east, north), crs
            )
        else:
            from .readers import read_vector

            gdf = read_vector(str(resolved_path))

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
        self,
        path: str,
        crs: str = "EPSG:4326",
        if_none_match: Optional[str] = None,
        no_cache: bool = False,
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """Get bounds asynchronously."""
        resolved_path = resolve_and_validate_path(path)

        cache_key = generate_cache_key(resolved_path, crs)
        etag = generate_etag(cache_key)

        if (not no_cache) and etag_matches(if_none_match, etag):
            headers = create_bounds_headers(etag)
            raise HTTPException(status_code=304, headers=headers)

        loop = asyncio.get_event_loop()
        bounds = await loop.run_in_executor(
            self.executor, get_vector_bounds, str(resolved_path), crs
        )

        west, south, east, north = bounds
        response_data = {"west": west, "south": south, "east": east, "north": north}

        headers = create_bounds_headers(etag)
        if no_cache:
            headers["X-Cache"] = "BYPASS"
            headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            headers["Pragma"] = "no-cache"
            headers["Expires"] = "0"
        return response_data, headers

    def _normalize_crs_to_string(self, crs: Optional[Any]) -> str:
        """Normalize CRS to string format (handles dict/PROJ JSON, string, or None)."""
        if crs is None:
            return "EPSG:4326"

        if isinstance(crs, str):
            return crs

        # Handle dict/PROJ JSON format
        if isinstance(crs, dict):
            try:
                # Try to extract EPSG code from PROJ JSON
                if "id" in crs and isinstance(crs["id"], dict):
                    auth = crs["id"].get("authority", "")
                    code = crs["id"].get("code")
                    if auth.upper() == "EPSG" and code:
                        return f"EPSG:{code}"

                # Fallback: use pyproj to convert
                from pyproj import CRS

                crs_obj = CRS.from_user_input(crs)
                epsg_code = crs_obj.to_epsg()
                if epsg_code:
                    return f"EPSG:{epsg_code}"
                return str(crs_obj)
            except Exception:
                logger.warning(f"Failed to normalize CRS dict {crs}, using default")
                return "EPSG:4326"

        # Try to convert to string
        try:
            return str(crs)
        except Exception:
            logger.warning(f"Failed to convert CRS {crs} to string, using default")
            return "EPSG:4326"

    def _extract_metadata_duckdb(self, resolved_path: Path) -> Dict[str, Any]:
        """Extract metadata from Parquet file using DuckDB.

        Uses DuckDB SQL queries to extract:
        - Feature count
        - Bounds (in source CRS)
        - Geometry types
        - Attributes list
        - Statistics for numeric attributes

        Args:
            resolved_path: Path to parquet file

        Returns:
            DatasetMetadata dict (via .model_dump())
        """
        if not _DUCKDB_AVAILABLE:
            raise RuntimeError(
                "DuckDB is required for metadata extraction but is not available"
            )

        # Only support Parquet files
        if resolved_path.suffix.lower() != ".parquet":
            raise ValueError(
                f"Unsupported file format: {resolved_path.suffix}. Only .parquet files are supported for metadata extraction."
            )

        # Hardcode geometry column name (standard GeoParquet convention)
        geom_col = "geometry"
        geom_col_quoted = f'"{geom_col}"'

        conn = self._get_thread_local_conn()
        parquet_path = str(resolved_path)

        # Get column names from parquet metadata (reliable)
        try:
            _, _, all_cols = get_parquet_geo_info(resolved_path)
        except Exception:
            # Fallback: empty list if metadata extraction fails
            all_cols = []

        # Get attributes (exclude geometry column)
        attributes = [col for col in all_cols if col != geom_col]

        # 1. Feature count
        count_row = conn.execute(
            "SELECT COUNT(*) FROM read_parquet(?)", [parquet_path]
        ).fetchone()
        feature_count = int(count_row[0]) if count_row else 0

        # 2. Bounds - use get_vector_bounds from readers.py which correctly reads GeoParquet bounds
        # This uses geopandas to read the file and get total_bounds, which is the correct bounds
        # Get bounds in source CRS (will be transformed to source CRS by get_vector_bounds)
        # First get source CRS
        try:
            _, src_crs, _ = get_parquet_geo_info(resolved_path)
            src_crs_str = (
                self._normalize_crs_to_string(src_crs) if src_crs else "EPSG:4326"
            )
        except Exception:
            src_crs_str = "EPSG:4326"

        # Get bounds in source CRS
        bounds_result = get_vector_bounds(str(resolved_path), crs=src_crs_str)
        if bounds_result and all(v is not None for v in bounds_result):
            west, south, east, north = bounds_result
            print(
                f"[DEBUG] Bounds from get_vector_bounds for {resolved_path}: west={west}, south={south}, east={east}, north={north}, crs={src_crs_str}"
            )
        else:
            # Fallback: empty bounds
            west = south = east = north = 0.0
            print(
                f"[DEBUG] Empty bounds for {resolved_path}: west={west}, south={south}, east={east}, north={north}"
            )

        # 3. Geometry types
        geom_types_query = f"""
            SELECT DISTINCT ST_GeometryType({geom_col_quoted}) AS geom_type
            FROM read_parquet(?)
            WHERE {geom_col_quoted} IS NOT NULL
        """
        geom_types_rows = conn.execute(geom_types_query, [parquet_path]).fetchall()
        geometry_types = [row[0] for row in geom_types_rows if row[0]]

        # 4. Statistics for numeric attributes
        statistics: Dict[str, Dict[str, float]] = {}
        for attr in attributes:
            try:
                # Use identifier quoting for column names
                attr_quoted = f'"{attr}"'
                # Check if column is numeric by trying to compute statistics
                stats_query = f"""
                    SELECT
                        MIN(CAST({attr_quoted} AS DOUBLE)) AS min_val,
                        MAX(CAST({attr_quoted} AS DOUBLE)) AS max_val,
                        AVG(CAST({attr_quoted} AS DOUBLE)) AS mean_val,
                        PERCENTILE_CONT(0.02) WITHIN GROUP (ORDER BY CAST({attr_quoted} AS DOUBLE)) AS p2_val,
                        PERCENTILE_CONT(0.98) WITHIN GROUP (ORDER BY CAST({attr_quoted} AS DOUBLE)) AS p98_val
                    FROM read_parquet(?)
                    WHERE {attr_quoted} IS NOT NULL
                """
                stats_row = conn.execute(stats_query, [parquet_path]).fetchone()

                if stats_row and stats_row[0] is not None:
                    min_val, max_val, mean_val, p2_val, p98_val = stats_row
                    statistics[attr] = StatisticsResponse(
                        min=float(min_val),
                        max=float(max_val),
                        mean=float(mean_val),
                        p2=float(p2_val),
                        p98=float(p98_val),
                    ).model_dump()
            except Exception:
                # Skip attributes that can't be computed (non-numeric, etc.)
                pass

        # Get CRS from parquet metadata (optional, defaults to EPSG:4326)
        try:
            _, src_crs, _ = get_parquet_geo_info(resolved_path)
            output_crs = self._normalize_crs_to_string(src_crs)
        except Exception:
            # Default to EPSG:4326 if CRS extraction fails
            output_crs = "EPSG:4326"

        md = DatasetMetadata(
            bounds=BoundsResponse(
                west=float(west),
                south=float(south),
                east=float(east),
                north=float(north),
            ),
            crs=output_crs,
            crs_wkt=None,
            type="vector",
            raster_info=None,
            vector_info=VectorInfo(
                feature_count=feature_count,
                geometry_types=geometry_types,
                attributes=attributes,
                statistics=statistics if statistics else None,
            ),
        )
        # Exclude None values from response (removes crs_wkt and raster_info for vector data)
        return md.model_dump(exclude_none=True)

    async def get_metadata(self, path: str) -> Dict[str, Any]:
        """Get vector metadata using DuckDB.

        Only supports Parquet files. Returns comprehensive metadata including:
        - Bounds (west, south, east, north) in the source CRS from the GeoParquet file
        - Feature count
        - Geometry types
        - Attributes list
        - Statistics for numeric attributes
        - CRS (from the GeoParquet file metadata, defaults to EPSG:4326 if not found)

        Args:
            path: Path to parquet file

        Returns:
            DatasetMetadata dict (via .model_dump()) with bounds in source CRS
        """
        resolved_path = resolve_and_validate_path(path)

        # Run metadata extraction in executor (DuckDB operations are blocking)
        # This extracts bounds in the source CRS and uses the CRS from the GeoParquet file
        loop = asyncio.get_event_loop()
        metadata = await loop.run_in_executor(
            self.executor, self._extract_metadata_duckdb, resolved_path
        )

        # Return metadata as-is (bounds are already in source CRS, no transformation needed)
        return metadata


# Global service instance
vector_tile_service = VectorTileService()
