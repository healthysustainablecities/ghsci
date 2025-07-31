"""
Storage backend implementations.

Provides unified interface for data persistence and retrieval across
different storage systems (memory, DuckDB).

ARCHITECTURE NOTE:
Storage backends are responsible ONLY for:
1. Storing already-loaded data (GeoDataFrames, arrays, etc.)
2. Retrieving stored data by key
3. Querying stored data with optional filters
4. Checking data existence

Storage backends are NOT responsible for:
1. Loading external files (use datasources package)
2. Format-specific parsing (use datasources package)
3. Network data acquisition (use datasources package)

ENHANCED WITH:
- Projection-aware storage for optimal CRS handling
- Automatic CRS optimization for spatial operations
"""

from abc import ABC, abstractmethod
import logging
import re
import warnings
from typing import Any, Dict, List, Optional

from ghsci.settings.core_config import CoreConfig
from .connection_manager import get_connection_manager

from .connection_manager import get_connection_manager

import geopandas as gpd
from shapely import from_wkt
import pandas as pd

logger = logging.getLogger(__name__)


class StorageError(Exception):
    """Base exception for storage operations."""
    pass


class DataNotFoundError(StorageError):
    """Raised when data is not found in storage."""
    pass


class QueryError(StorageError):
    """Raised when a query operation fails."""
    pass


class StorageBackend(ABC):
    """
    Abstract base class for storage backends.
    
    Provides unified interface for data persistence and retrieval.
    Storage backends handle already-loaded data, not external file loading.
    """
    
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        """Initialize storage backend with configuration."""
        self.config = config or {}
    
    @abstractmethod
    def retrieve(self, key: str, **kwargs) -> Any:
        """Retrieve data from storage by key."""
        pass
    
    @abstractmethod
    def store(self, data: Any, key: str, **kwargs) -> None:
        """
        Store data in storage.
        
        Args:
            data: Data to store
            key: Storage key/identifier
            **kwargs: Storage-specific options (e.g., flatten_index for DuckDB)
        """
        pass
    
    @abstractmethod
    def query(self, key: str, query: Optional[str] = None, **kwargs) -> Any:
        """Query data from storage by key and optional query."""
        pass
    
    @abstractmethod
    def exists(self, key: str) -> bool:
        """Check if data exists in storage."""
        pass
    



class MemoryBackend(StorageBackend):
    """
    In-memory storage backend.
    
    Default backend for small to medium datasets.
    Uses Python objects directly - fastest but memory-intensive.
    """
    
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self._cache: Dict[str, Any] = {}
    
    def retrieve(self, key: str, **kwargs) -> Any:
        """Retrieve data from memory cache by key."""
        if key not in self._cache:
            raise DataNotFoundError(f"Data not found: {key}")
        return self._cache[key]
    
    def store(self, data: Any, key: str, flatten_index: bool = True, **kwargs) -> None:
        """
        Store data in memory cache.
        
        Args:
            data: Data to store
            key: Cache key
            flatten_index: Whether to flatten DataFrame/GeoDataFrame index (default: True)
            **kwargs: Additional options
        """
        # For memory backend, we can optionally flatten the index
        if flatten_index and hasattr(data, 'index'):
            import pandas as pd
            import geopandas as gpd
            
            if isinstance(data, (pd.DataFrame, gpd.GeoDataFrame)):
                # Flatten index if it contains meaningful data (not RangeIndex)
                if data.index.name is not None or not isinstance(data.index, pd.RangeIndex):
                    data = data.reset_index()
                    # Rename common OSM index names for consistency
                    # if 'feature_id' in data.columns:
                    #     data = data.rename(columns={'feature_id': 'osm_id'})
                    # elif 'index' in data.columns and data.index.name is None:
                    #     data = data.rename(columns={'index': 'osm_id'})
        
        self._cache[key] = data
    
    def query(self, key: str, query: Optional[str] = None, **kwargs) -> Any:
        """Query data from memory cache by key and optional query."""
        if key not in self._cache:
            raise DataNotFoundError(f"Data not found: {key}")
        
        data = self._cache[key]
        if query and hasattr(data, 'query'):
            try:
                return data.query(query)
            except Exception as e:
                raise QueryError(f"Query failed: {str(e)}")
        return data
    
    def exists(self, key: str) -> bool:
        """Check if data exists in cache."""
        return key in self._cache


class DuckDBBackend(StorageBackend):
    """
    DuckDB storage backend for large datasets.
    
    Provides efficient storage and retrieval for large spatial datasets
    with SQL querying capabilities and spatial indexing.
    Uses the global connection manager for efficient connection handling.
    """
    
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        
        self.init_duckdb_config(config)
        self.init_database_config(config)    

        self._connection_manager = get_connection_manager(
            self.db_path,
            max_memory=self.max_memory,
            threads=self.threads,
            auto_load_spatial=self.auto_load_spatial,
            auto_load_geoarrow=self.auto_load_geoarrow
        )

    def init_database_config(self, config: Optional[Dict[str, Any]] = None):
        if config is None or 'db_path' not in config:
            self.db_path = str(CoreConfig.db_url)
        else:
            # If db_path is explicitly provided, use it (but don't default to in-memory)
            provided_path = config.get('db_path')
            if provided_path is None or provided_path == '':
                # If db_path is None or empty, fall back to official database
                self.db_path = str(CoreConfig.db_url)
            else:
                self.db_path = provided_path
        
        # Get default schema from config.region
        if config is None or 'schema' not in config:
            from ghsci.settings import config as ghsci_config
            self.default_schema = ghsci_config.region
        else:
            self.default_schema = config.get('schema', 'public')

    def init_duckdb_config(self, config: Optional[Dict[str, Any]] = None):
        """Initialize DuckDB configuration."""
        self.auto_index_spatial = config.get('auto_index_spatial', True) if config else True
        self.max_memory = config.get('max_memory', '8GB') if config else '8GB'
        self.threads = config.get('threads', 4) if config else 4
        self.auto_load_spatial = config.get('auto_load_spatial', True) if config else True
        self.auto_load_geoarrow = config.get('auto_load_geoarrow', True) if config else True
    
    @property
    def connection(self):
        """Get DuckDB write connection from the connection manager."""
        return self._connection_manager.get_connection()
    
    
    def _normalize_identifier(self, identifier: str) -> str:
        """Normalize and sanitize identifiers (table/column names)."""
        import re
        normalized = re.sub(r'[^a-zA-Z0-9_]', '_', str(identifier))
        if not normalized or normalized[0].isdigit():
            normalized = f"_{normalized}"
        return normalized


    def _convert_to_spatial_if_needed(self, df: pd.DataFrame) -> Any:
        """Convert DataFrame to GeoDataFrame if geometry column exists."""
        if 'geometry' in df.columns:
            from shapely import from_wkt
            
            def safe_from_wkt(x):
                try:
                    return from_wkt(str(x)) if pd.notna(x) else None
                except:
                    return None
            
            df['geometry'] = df['geometry'].apply(safe_from_wkt)
            return gpd.GeoDataFrame(df, geometry='geometry')
        
        return df

    def _validate_sql_query(self, query: str) -> bool:
        """Validate SQL query to prevent injection attacks."""
        dangerous = ['drop', 'delete', 'insert', 'update', 'create', 'alter', 'truncate', '--', '/*', '*/', ';']
        query_upper = query.lower()
        return not any(d in query_upper for d in dangerous)
    
    
    def store(self, data: Any, key: str, schema: str = None, **_) -> None:
        """Store data in DuckDB table."""
        if schema is None:
            schema = self.default_schema
            
        schema_name = self._normalize_identifier(schema)
        table_name = self._normalize_identifier(key)
        
        try:
            self._connection_manager.execute_write(f'CREATE SCHEMA IF NOT EXISTS "{schema_name}"')
            self._connection_manager.execute_write(f'DROP TABLE IF EXISTS "{schema_name}"."{table_name}"')
            
            import pandas as pd
            import geopandas as gpd
            
            if isinstance(data, gpd.GeoDataFrame):
                data = data.copy()
                if 'geometry' in data.columns:
                    # Convert geometry to WKT string for DuckDB storage
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore", UserWarning)
                        data['geometry'] = data['geometry'].apply(lambda x: x.wkt if x is not None else None)
            elif not hasattr(data, 'to_sql'):
                data = pd.DataFrame(data)
            
            self.connection.register("temp_df", data)
            self.connection.execute(f'CREATE TABLE "{schema_name}"."{table_name}" AS SELECT * FROM temp_df')
            self.connection.unregister("temp_df")
            
        except Exception as e:
            raise StorageError(f"Failed to store data: {str(e)}")
    
    def retrieve(self, key: str, *, columns: Optional[List[str]] = None, 
                 where: Optional[str] = None, limit: Optional[int] = None, 
                 offset: Optional[int] = None, order_by: Optional[str] = None,
                 direction: str = "ASC", schema: str = None) -> Any:
        """
        Retrieve data from storage by key with basic filtering.
        
        Args:
            key: Storage key (table name in DuckDB)
            columns: Specific columns to return
            where: Simple WHERE clause filter
            limit: Maximum rows to return
            offset: Rows to skip
            order_by: Column to sort by
            direction: Sort direction (ASC/DESC)
            schema: Database schema
        
        Returns:
            GeoDataFrame for spatial data, DataFrame for non-spatial data
        """
        if schema is None:
            schema = self.default_schema
            
        schema_name = self._normalize_identifier(schema)
        table_name = self._normalize_identifier(key)
        
        # Build query
        query_parts = ["SELECT"]
        
        if columns:
            safe_columns = [self._normalize_identifier(col) for col in columns]
            query_parts.append(", ".join(f'"{col}"' for col in safe_columns))
        else:
            query_parts.append("*")
        
        query_parts.append(f'FROM "{schema_name}"."{table_name}"')
        
        if where:
            if not self._validate_sql_query(where):
                raise QueryError("Invalid WHERE clause")
            query_parts.append(f"WHERE {where}")
        
        if order_by:
            safe_order = self._normalize_identifier(order_by)
            direction = direction.upper()
            if direction not in ['ASC', 'DESC']:
                direction = 'ASC'
            query_parts.append(f'ORDER BY "{safe_order}" {direction}')
        
        if limit is not None:
            try:
                limit_val = int(limit)
                if limit_val > 0:
                    query_parts.append(f"LIMIT {limit_val}")
            except (ValueError, TypeError):
                raise QueryError("Invalid limit")
        
        if offset is not None:
            try:
                offset_val = int(offset)
                if offset_val >= 0:
                    query_parts.append(f"OFFSET {offset_val}")
            except (ValueError, TypeError):
                raise QueryError("Invalid offset")
        
        try:
            sql = " ".join(query_parts)
            result = self._connection_manager.execute_read(sql)
            df = result.fetchdf()
            
            if df.empty:
                return gpd.GeoDataFrame() if 'geometry' in (columns or []) else pd.DataFrame()
            
            return self._convert_to_spatial_if_needed(df)
            
        except Exception as e:
            if "does not exist" in str(e).lower():
                raise DataNotFoundError(f"Storage key '{key}' not found")
            raise StorageError(f"Failed to retrieve data: {str(e)}")

    def query(self, sql: str, *, params: Optional[tuple] = None) -> Any:
        """
        Execute SQL queries - advanced interface for complex operations.
        
        Purpose: Run any SQL (joins, aggregations, CTEs) beyond simple table access.
        
        Args:
            sql: Complete SQL query string
            params: Parameters for parameterized queries
        
        Returns:
            GeoDataFrame or DataFrame
        
        Examples:
            >>> df = backend.query("SELECT * FROM restaurants WHERE amenity='restaurant' LIMIT 5")
            >>> df = backend.query("SELECT amenity, COUNT(*) FROM restaurants GROUP BY amenity")
        """
        try:
            result = self._connection_manager.execute_read(sql, params)
            return self._convert_to_spatial_if_needed(result.fetchdf())
        except Exception as e:
            raise StorageError(f"Query failed: {str(e)}")
    
    def exists(self, key: str, schema: str = None) -> bool:
        """Check if storage key exists."""
        if schema is None:
            schema = self.default_schema
            
        schema_name = self._normalize_identifier(schema)
        table_name = self._normalize_identifier(key)
        
        try:
            sql = """SELECT COUNT(*) FROM information_schema.tables 
                     WHERE table_schema = ? AND table_name = ?"""
            result = self._connection_manager.execute_read(sql, (schema_name, table_name))
            return result.fetchone()[0] > 0
        except:
            return False
    
    def list_tables(self, schema: str = None) -> List[str]:
        """List all storage keys in schema."""
        if schema is None:
            schema = self.default_schema
        
        try:
            result = self._connection_manager.execute_read(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = ?", 
                (self._normalize_identifier(schema),)
            )
            return result.fetchdf()['table_name'].tolist()
        except:
            return []
    
    def get_info(self, key: str, schema: str = None) -> Dict[str, Any]:
        """Get information about stored data."""
        if schema is None:
            schema = self.default_schema
            
        schema_name = self._normalize_identifier(schema)
        table_name = self._normalize_identifier(key)
        
        try:
            count = self._connection_manager.execute_read(
                f'SELECT COUNT(*) FROM "{schema_name}"."{table_name}"'
            ).fetchone()[0]
            
            columns = self._connection_manager.execute_read(
                f'DESCRIBE "{schema_name}"."{table_name}"'
            ).fetchdf().to_dict('records')
            
            return {'key': key, 'rows': count, 'columns': columns}
        except Exception as e:
            raise StorageError(f"Failed to get info: {str(e)}")