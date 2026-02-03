"""Service layer for MVT operations.

Core business logic for vector tile generation and feature querying
using DuckDB. Adapted from fast-geoparquet-features patterns.
"""

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import duckdb
import geopandas as gpd
from fastapi import HTTPException

import ghsci.settings as settings_mod
from ghsci.cache.unified import get_namespace_cache

from .cql2 import parse_cql2_filter
from .formats import format_features, parse_bbox
from .path_validator import validate_and_resolve_path

logger = logging.getLogger(__name__)


class MVTService:
    """Service for MVT operations using DuckDB."""

    def __init__(self):
        # Thread-local DuckDB connections
        self._thread_local = threading.local()

        # Thread pool for blocking operations
        import multiprocessing
        from concurrent.futures import ThreadPoolExecutor

        # Create our own thread pool (similar to vectors implementation but independent)
        max_workers = getattr(settings_mod.get_settings().core, "mvt_max_workers", 4)
        if max_workers <= 0:
            max_workers = max(1, multiprocessing.cpu_count())
        self.executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="mvt"
        )

        # Separate cache for MVT operations
        self.cache = get_namespace_cache("mvt_tiles")

    def get_duckdb_connection(self) -> duckdb.DuckDBPyConnection:
        """Get thread-local DuckDB connection with spatial extension."""
        if not hasattr(self._thread_local, "conn"):
            conn = duckdb.connect()
            conn.execute("LOAD spatial;")
            self._thread_local.conn = conn
            logger.debug(
                f"Created DuckDB connection for thread {threading.current_thread().name}"
            )
        return self._thread_local.conn

    async def get_vector_tile(
        self,
        z: int,
        x: int,
        y: int,
        path: str,
        layer: str = "layer",
        filter_expr: Optional[str] = None,
    ) -> bytes:
        """Generate vector tile from Parquet file."""
        try:
            resolved_path = validate_and_resolve_path(path)
        except HTTPException:
            # Return empty tile for invalid paths
            return self._create_empty_tile(z, x, y, layer)

        if resolved_path.suffix.lower() != ".parquet":
            raise HTTPException(
                status_code=400,
                detail="MVT tiles require a Parquet source file.",
            )

        try:
            # Parse CQL filter
            cql_filter = parse_cql2_filter(filter_expr)

            # Generate tile in thread pool
            loop = asyncio.get_event_loop()
            tile_data = await loop.run_in_executor(
                self.executor,
                self._generate_tile,
                resolved_path,
                z,
                x,
                y,
                layer,
                cql_filter,
            )

            return tile_data

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Tile generation failed z={z} x={x} y={y} path={path}: {e}")
            return self._create_empty_tile(z, x, y, layer)

    async def get_features(
        self,
        path: str,
        bbox: Optional[str] = None,
        filter_expr: Optional[str] = None,
        limit: int = 10000,
        offset: int = 0,
        output_format: str = "geojson",
    ) -> Tuple[Any, Dict[str, str]]:
        """Query features from Parquet file."""
        resolved_path = validate_and_resolve_path(path)

        # Parse bbox if provided
        spatial_filter = None
        if bbox:
            west, south, east, north = parse_bbox(bbox)
            spatial_filter = f"ST_Intersects(geometry, ST_GeomFromText('POLYGON(({west} {south}, {east} {south}, {east} {north}, {west} {north}, {west} {south}))', 4326))"

        # Parse CQL filter
        cql_filter = parse_cql2_filter(filter_expr)

        # Build WHERE clause
        where_conditions = []
        if spatial_filter:
            where_conditions.append(spatial_filter)
        if cql_filter:
            where_conditions.append(f"({cql_filter})")

        where_clause = " AND ".join(where_conditions) if where_conditions else "1=1"

        # Execute query in thread pool
        loop = asyncio.get_event_loop()
        gdf = await loop.run_in_executor(
            self.executor,
            self._query_features,
            resolved_path,
            where_clause,
            limit,
            offset,
        )

        # Format response
        from .models import OutputFormat

        format_enum = OutputFormat(output_format.lower())
        return format_features(gdf, format_enum)

    async def get_metadata(self, path: str) -> Dict[str, Any]:
        """Get metadata for Parquet file."""
        resolved_path = validate_and_resolve_path(path)

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            self.executor, self._extract_metadata, resolved_path
        )

    def _generate_tile(
        self, path: Path, z: int, x: int, y: int, layer: str, cql_filter: str
    ) -> bytes:
        """Generate MVT tile data using DuckDB."""
        logger.info(f"Generating tile {z}/{x}/{y} for path {path}")
        conn = self.get_duckdb_connection()

        # Build SQL query for MVT generation
        sql = f"""
        WITH env3857 AS (
            SELECT ST_TileEnvelope(?, ?, ?) AS e3857
        ),
        env4326 AS (
            SELECT ST_Transform(e3857, 'EPSG:3857','EPSG:4326') AS e4326
            FROM env3857
        ),
        src AS (
            SELECT geometry, *
            FROM read_parquet(?)
            WHERE ST_IsValid(geometry)
                AND ST_Intersects(geometry, (SELECT e4326 FROM env4326))
                {f"AND ({cql_filter})" if cql_filter else ""}
        ),
        vtgeom AS (
            SELECT
                * EXCLUDE (geometry),
                ST_AsMVTGeom(
                    ST_Transform(geometry, 'EPSG:4326','EPSG:3857'),
                    (SELECT ST_Extent(e3857) FROM env3857)
                ) AS geom
            FROM src
        )
        SELECT ST_AsMVT(vtgeom, ?) AS mvt FROM vtgeom;
        """

        try:
            result = conn.execute(sql, [z, x, y, str(path), layer]).fetchone()

            if result and result[0]:
                return bytes(result[0])
            else:
                return self._create_empty_tile(z, x, y, layer)

        except Exception as e:
            logger.error(f"DuckDB tile generation failed: {e}")
            return self._create_empty_tile(z, x, y, layer)

    def _create_empty_tile(self, z: int, x: int, y: int, layer: str) -> bytes:
        """Create empty MVT tile."""
        try:
            import mapbox_vector_tile as mvt
            import mercantile

            # Get tile bounds for proper encoding
            west, south, east, north = mercantile.bounds(x, y, z)

            tile_spec = [{"name": layer, "features": []}]
            default_options = {
                "quantize_bounds": (west, south, east, north),
                "extents": 4096,
            }

            return mvt.encode(tile_spec, default_options=default_options)

        except Exception as e:
            logger.error(f"Failed to create empty tile: {e}")
            # Return minimal empty tile
            return (
                b'\x1aJ\x0a\x04none\x12\x04none\x18\xc0\x04"\x04\x00\x00\x00\x00(\x01'
            )

    def _query_features(
        self, path: Path, where_clause: str, limit: int, offset: int
    ) -> gpd.GeoDataFrame:
        """Query features from Parquet file."""
        conn = self.get_duckdb_connection()

        sql = f"""
        SELECT geometry, *
        FROM read_parquet(?)
        WHERE ST_IsValid(geometry) AND ({where_clause})
        LIMIT ? OFFSET ?;
        """

        try:
            result = conn.execute(sql, [str(path), limit, offset])

            # Convert to GeoDataFrame
            # DuckDB result to pandas, then to geopandas
            df = result.fetchdf()

            if df.empty:
                return gpd.GeoDataFrame([], geometry=[], crs="EPSG:4326")

            # Convert WKB geometry to shapely
            import shapely.wkb

            df["geometry"] = df["geometry"].apply(
                lambda x: shapely.wkb.loads(bytes(x)) if x else None
            )

            return gpd.GeoDataFrame(df, geometry="geometry", crs="EPSG:4326")

        except Exception as e:
            logger.error(f"Feature query failed: {e}")
            return gpd.GeoDataFrame([], geometry=[], crs="EPSG:4326")

    def _extract_metadata(self, path: Path) -> Dict[str, Any]:
        """Extract metadata from Parquet file."""
        conn = self.get_duckdb_connection()

        try:
            # Get basic info
            info_sql = "SELECT COUNT(*) as count FROM read_parquet(?);"
            count_result = conn.execute(info_sql, [str(path)]).fetchone()
            feature_count = count_result[0] if count_result else 0

            # Get geometry types
            geom_sql = """
            SELECT DISTINCT ST_GeometryType(geometry) as geom_type
            FROM read_parquet(?)
            WHERE geometry IS NOT NULL;
            """
            geom_results = conn.execute(geom_sql, [str(path)]).fetchall()
            geometry_types = [row[0] for row in geom_results if row[0]]

            # Get bounds (simplified - in production you'd want proper bounds calculation)
            bounds_sql = """
            SELECT
                MIN(ST_X(geometry)) as west,
                MIN(ST_Y(geometry)) as south,
                MAX(ST_X(geometry)) as east,
                MAX(ST_Y(geometry)) as north
            FROM read_parquet(?)
            WHERE geometry IS NOT NULL;
            """
            bounds_result = conn.execute(bounds_sql, [str(path)]).fetchone()

            if bounds_result and all(x is not None for x in bounds_result):
                west, south, east, north = bounds_result
            else:
                west, south, east, north = -180, -90, 180, 90

            # Get column names
            columns_sql = "DESCRIBE SELECT * FROM read_parquet(?);"
            columns_result = conn.execute(columns_sql, [str(path)]).fetchall()
            attributes = [row[0] for row in columns_result if row[0] != "geometry"]

            return {
                "bounds": {
                    "west": float(west),
                    "south": float(south),
                    "east": float(east),
                    "north": float(north),
                },
                "crs": "EPSG:4326",  # Assuming WGS84
                "feature_count": feature_count,
                "geometry_types": geometry_types,
                "attributes": attributes,
            }

        except Exception as e:
            logger.error(f"Metadata extraction failed: {e}")
            return {
                "bounds": {"west": -180, "south": -90, "east": 180, "north": 90},
                "crs": "EPSG:4326",
                "feature_count": 0,
                "geometry_types": [],
                "attributes": [],
            }


# Global service instance
mvt_service = MVTService()
