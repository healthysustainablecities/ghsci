"""MVT (Mapbox Vector Tile) API endpoints using DuckDB.

This module provides FastAPI endpoints for serving vector tiles and features
from GeoParquet files using DuckDB spatial extension. Adapted from
fast-geoparquet-features repository for local filesystem access.
"""

from .router import router

__all__ = ["router"]
