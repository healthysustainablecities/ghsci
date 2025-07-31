"""
Unified storage abstraction layer for spatial data processing.

Provides pluggable storage backends for different data processing needs:
- Memory: Fast processing for small to medium datasets
- DuckDB: Efficient processing for large datasets with spatial indexing
"""

from typing import Dict, Any, Optional, Type
from pathlib import Path
from .backends import (
    StorageBackend, 
    MemoryBackend, 
    DuckDBBackend,
    StorageError,
    DataNotFoundError,
    QueryError
)
from .registry import (
    StorageRegistry, 
    register_backend, 
    get_backend,
    create,
    list
)
from .connection_manager import (
    DuckDBConnectionManager,
    get_connection_manager,
    close_connection_manager,
    execute_write,
    execute_read,
    get_connection,
    create_table,
    drop_table,
    table_exists,
    list_tables
)


def store_place_network(path: str, backend_name: str = "memory", key: Optional[str] = None, backend_instance: Optional[StorageBackend] = None, **kwargs) -> Any:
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
    "StorageRegistry",
    "register_backend",
    "get_backend",
    "create",
    "list",
    "store_place_network",
    "DuckDBConnectionManager",
    "get_connection_manager",
    "close_connection_manager",
    "execute_write",
    "execute_read",
    "get_connection",
    "create_table",
    "drop_table",
    "table_exists",
    "list_tables"
]