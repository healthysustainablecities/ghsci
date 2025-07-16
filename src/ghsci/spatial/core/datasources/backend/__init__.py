"""
Backend registry and core backend types.

Provides the Backend base class, registry, and built-in backend types.
"""
from .base import Backend, register_backend, BACKEND_REGISTRY
from .pbf_backend import PBFBackend
from .duckdb_backend import DuckDBBackend
from .geojson_backend import GeoJSONBackend

__all__ = [
    "Backend",
    "register_backend",
    "BACKEND_REGISTRY",
    "PBFBackend",
    "DuckDBBackend",
    "GeoJSONBackend"
]
