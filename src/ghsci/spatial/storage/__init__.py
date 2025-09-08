"""
Unified storage abstraction layer for spatial data processing.

Provides pluggable storage backends for different data processing needs:
- Memory: Fast processing for small to medium datasets
- DuckDB: Efficient processing for large datasets with spatial indexing
"""

from pathlib import Path
from typing import Any, Dict, Optional, Type

# Import core schemas to register them
from . import core_schemas
from .backends import (
    DataNotFoundError,
    DuckDBBackend,
    MemoryBackend,
    QueryError,
    StorageBackend,
    StorageError,
)
from .connection_manager import (
    ConnectionPool,
    close_all_connections,
    close_connection,
    configure_connection,
    connection_context,
    execute_read,
    execute_write,
    get_connection,
)
from .registry import BackendRegistry
from .registry import create_backend as create
from .registry import get_backend
from .registry import list_backends as list
from .registry import register_backend


def store_place_network(
    path: str,
    backend_name: str = "memory",
    key: Optional[str] = None,
    backend_instance: Optional[StorageBackend] = None,
    **kwargs,
) -> Any:
    """
    Load data and store it in the specified backend.

    This is a convenience function that combines loading and storage.
    For more control, use load() from datasources package and
    store() from storage backends separately.

    Args:
        path: File path to load
        backend_name: Storage backend to use ('memory' or 'duckdb') - ignored if backend_instance is provided
        key: Storage key (auto-generated if None)
        backend_instance: Existing storage backend instance (optional)
        **kwargs: Additional parameters passed to load()

    Returns:
        Loaded data

    Examples:
        >>> # Load and store in memory
        >>> gdf = store_place_network("data.osm.pbf", backend_name="memory")

        >>> # Load and store in DuckDB with custom key
        >>> gdf = store_place_network("large_data.osm.pbf", backend_name="duckdb", key="my_data")

        >>> # Load with filtering and store
        >>> gdf = store_place_network("data.osm.pbf",
        ...                           backend_name="duckdb",
        ...                           tags={"highway": True})

        >>> # Use existing backend instance
        >>> my_backend = create("memory")
        >>> gdf = store_place_network("data.osm.pbf", backend_instance=my_backend)
    """
    # Import here to avoid circular imports
    from ..datasources import load

    # Load the data
    data = load(path, **kwargs)

    # Use provided backend or create new one
    if backend_instance is None:
        backend_instance = create(backend_name)

    # Generate key if not provided
    if key is None:
        key = f"loaded_{Path(path).stem}"

    # Store the data
    backend_instance.store(data, key)

    return data


__all__ = [
    "StorageBackend",
    "MemoryBackend",
    "DuckDBBackend",
    "StorageError",
    "DataNotFoundError",
    "QueryError",
    "BackendRegistry",
    "register_backend",
    "get_backend",
    "create",
    "list",
    "store_place_network",
    "ConnectionPool",
    "configure_connection",
    "get_connection",
    "close_connection",
    "close_all_connections",
    "execute_write",
    "execute_read",
    "connection_context",
]
