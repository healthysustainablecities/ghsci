"""
Storage backend implementations.

Provides unified interface for data persistence and retrieval across
different storage systems (memory, DuckDB).

Storage backends handle:
- Storing loaded data (GeoDataFrames, arrays, etc.)
- Retrieving stored data by key
- Querying stored data with filters
- Checking data existence

Storage backends do NOT handle:
- Loading external files (use datasources package)
- Format parsing (use datasources package)
- Network data acquisition (use datasources package)
"""

import json
import logging
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

import geopandas as gpd
import pandas as pd
from shapely.wkb import loads as from_wkb

from ghsci.settings.core_config import CoreConfig

from .connection_manager import (
    configure_connection,
    execute_read,
    execute_write,
    get_connection,
)
from .schema_registry import ensure_schema
from .type_registry import _global_registry as TypeRegistry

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
    """Abstract base class for storage backends."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        """Initialize storage backend with configuration."""
        self.config = config or {}

    @abstractmethod
    def retrieve(self, key: str, **kwargs) -> Any:
        """Retrieve data from storage by key."""
        pass

    @abstractmethod
    def store(self, data: Any, key: str, **kwargs) -> None:
        """Store data in storage."""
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
    """In-memory storage backend."""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self._cache: Dict[str, Any] = {}

    def retrieve(self, key: str, **kwargs) -> Any:
        """Retrieve data from memory cache by key."""
        if key not in self._cache:
            raise DataNotFoundError(f"Data not found: {key}")
        return self._cache[key]

    def store(self, data: Any, key: str, flatten_index: bool = True, **kwargs) -> None:
        """Store data in memory cache."""
        # For memory backend, we can optionally flatten the index
        if flatten_index and hasattr(data, "index"):
            if isinstance(data, (pd.DataFrame, gpd.GeoDataFrame)):
                # Flatten index if it contains meaningful data (not RangeIndex)
                if data.index.name is not None or not isinstance(
                    data.index, pd.RangeIndex
                ):
                    data = data.reset_index()

        self._cache[key] = data

    def query(self, key: str, query: Optional[str] = None, **kwargs) -> Any:
        """Query data from memory cache by key and optional query."""
        if key not in self._cache:
            raise DataNotFoundError(f"Data not found: {key}")

        data = self._cache[key]
        if query and hasattr(data, "query"):
            try:
                return data.query(query)
            except Exception as e:
                raise QueryError(f"Query failed: {str(e)}")
        return data

    def filter_by_tags(self, data: Any, tags: Dict[str, Any], logic: str = "OR") -> Any:
        """Filter a DataFrame/GeoDataFrame by OSM-like tag dictionary.

        Supports single values, list of values, and booleans (True: key exists and not empty;
        False: key missing or empty). Combines multiple tag conditions with OR logic.

        Args:
            data: pandas DataFrame or GeoDataFrame to filter
            tags: mapping of tag keys to values/list/bool
            logic: currently only "OR" is supported

        Returns:
            Same type as input with filtered rows
        """
        if data is None:
            return data
        if not isinstance(data, (pd.DataFrame, gpd.GeoDataFrame)):
            return data
        if len(data) == 0 or not tags:
            return data
        if logic.upper() != "OR":
            # For now we only implement OR to match utilities behavior
            logic = "OR"

        df = data
        conditions = []
        for key, value in tags.items():
            if key not in df.columns:
                continue
            if isinstance(value, list):
                cond = df[key].isin(value)
            elif isinstance(value, bool):
                if value:
                    cond = df[key].notna() & (df[key] != "")
                else:
                    cond = df[key].isna() | (df[key] == "")
            else:
                cond = df[key] == value
            conditions.append(cond)
        if not conditions:
            return df
        combined = conditions[0]
        for cond in conditions[1:]:
            combined = combined | cond
        return df[combined]

    def exists(self, key: str) -> bool:
        """Check if data exists in cache."""
        return key in self._cache


class DuckDBBackend(StorageBackend):
    """DuckDB storage backend with advanced type handling."""

    METADATA_TABLE_NAME = "table_metadata"

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self._init_database_config(config or {})
        self._initialize_schemas()

    def _init_database_config(self, config: Dict[str, Any]) -> None:
        """Initialize database configuration with simplified logic."""
        # Set database URL and schema with defaults from settings
        try:
            from ghsci.settings import settings

            default_db_url = str(settings.core.db_url)
            default_schema = (
                settings.user.region.name
                if hasattr(settings.user, "region")
                else "public"
            )
        except Exception:
            default_db_url = ":memory:"
            default_schema = "public"

        self.db_url = config.get("db_url", default_db_url)
        self.schema = config.get("schema") or config.get("region") or default_schema

        # Generate unique connection name
        self.connection_name = config.get("connection_name", f"duckdb_{id(self)}")

        # Extract connection parameters with defaults
        conn_params = {
            param: config[param]
            for param in [
                "max_memory",
                "threads",
                "auto_load_spatial",
                "auto_load_geoarrow",
            ]
            if param in config
        }

        # Configure the connection for this backend
        configure_connection(self.connection_name, db_url=self.db_url, **conn_params)

    @property
    def connection(self):
        """Get the connection for this backend."""
        return get_connection(self.connection_name)

    def _initialize_schemas(self):
        """Initialize required database schemas."""
        # Create schema for user data if it doesn't exist
        execute_write(
            f'CREATE SCHEMA IF NOT EXISTS "{self._normalize_identifier(self.schema)}"',
            name=self.connection_name,
        )

        # Ensure all required schemas exist using schema registry
        ensure_schema(self.connection, "table_metadata")
        ensure_schema(self.connection, "crs_metadata")

    def _normalize_identifier(self, identifier: str) -> str:
        """
        Normalize and sanitize identifiers (table/column names).

        Args:
            identifier: Raw identifier string

        Returns:
            Sanitized identifier safe for SQL use

        Examples:
            >>> backend._normalize_identifier("my-table")
            'my_table'
            >>> backend._normalize_identifier("123table")
            '_123table'
            >>> backend._normalize_identifier("table name")
            'table_name'
        """
        normalized = re.sub(r"[^a-zA-Z0-9_]", "_", str(identifier))
        if not normalized or normalized[0].isdigit():
            normalized = f"_{normalized}"
        return normalized

    def _store_metadata(
        self,
        table_name: str,
        schema_name: str,
        data_type: str,
        metadata: Dict[str, Any],
    ) -> None:
        """Store metadata for a table."""
        # Store metadata
        upsert_sql = f"""
        INSERT INTO {self.METADATA_TABLE_NAME}
            (table_name, schema_name, data_type, metadata, updated_at)
        VALUES (?, ?, ?, ?, NOW())
        ON CONFLICT (table_name, schema_name) DO UPDATE SET
            data_type = EXCLUDED.data_type,
            metadata = EXCLUDED.metadata,
            updated_at = NOW()
        """

        try:
            execute_write(
                upsert_sql,
                (table_name, schema_name, data_type, json.dumps(metadata)),
                name=self.connection_name,
            )
        except (ValueError, TypeError) as e:
            logger.warning(
                f"Invalid data in metadata for {schema_name}.{table_name}: {e}"
            )
        except Exception as e:
            logger.error(
                f"Failed to store metadata for {schema_name}.{table_name}: {e}"
            )
            raise

    def _get_metadata(
        self, table_name: str, schema_name: str
    ) -> Optional[Dict[str, Any]]:
        """Get metadata for a table."""
        query_sql = f"""
        SELECT data_type, metadata FROM {self.METADATA_TABLE_NAME}
        WHERE table_name = ? AND schema_name = ?
        """

        try:
            result = execute_read(
                query_sql, (table_name, schema_name), name=self.connection_name
            )
            row = result.fetchone()
            if row:
                return {"data_type": row[0], "metadata": json.loads(row[1])}
        except (ValueError, TypeError) as e:
            logger.warning(
                f"Invalid metadata format for {schema_name}.{table_name}: {e}"
            )
        except Exception as e:
            logger.error(f"Failed to get metadata for {schema_name}.{table_name}: {e}")
            raise

        return None

    def _convert_format(self, data: Any, source_format: str, target_format: str) -> Any:
        """Convert data between formats."""
        # Simple format conversion system - can be extended
        if source_format == "dataframe" and target_format == "geodataframe":
            if "geometry" in data.columns:
                return gpd.GeoDataFrame(data, geometry="geometry")
            else:
                raise StorageError(
                    f"Cannot convert to {target_format}: no geometry column"
                )

        elif source_format == "geodataframe" and target_format == "dataframe":
            return pd.DataFrame(data)

        # No conversion needed or possible
        return data

    def _build_retrieve_query(self, schema: str, table: str, **kwargs) -> str:
        """Build SQL query based on retrieval parameters."""
        return self._build_query_with_columns(schema, table, None, **kwargs)

    def _build_query_with_columns(
        self, schema: str, table: str, geometry_column: str = None, **kwargs
    ) -> str:
        """Build SQL query with optional geometry column handling."""
        query_parts = ["SELECT"]

        if "columns" in kwargs:
            safe_columns = []
            for col in kwargs["columns"]:
                safe_col = self._normalize_identifier(col)
                if geometry_column and col == geometry_column:
                    # Convert GEOMETRY to WKB for pandas compatibility
                    safe_columns.append(f'ST_AsWKB("{safe_col}") as "{safe_col}"')
                else:
                    safe_columns.append(f'"{safe_col}"')
            query_parts.append(", ".join(safe_columns))
        else:
            if geometry_column:
                query_parts.append(
                    f'*, ST_AsWKB("{geometry_column}") as "{geometry_column}_wkb"'
                )
            else:
                query_parts.append("*")

        query_parts.append(f'FROM "{schema}"."{table}"')

        # Add WHERE clause if provided
        if "where" in kwargs:
            where = kwargs["where"]
            if not self._validate_sql_query(where):
                raise QueryError("Invalid WHERE clause")
            query_parts.append(f"WHERE {where}")

        # Add ORDER BY if provided
        if "order_by" in kwargs:
            safe_order = self._normalize_identifier(kwargs["order_by"])
            direction = kwargs.get("direction", "ASC").upper()
            if direction not in ["ASC", "DESC"]:
                direction = "ASC"
            query_parts.append(f'ORDER BY "{safe_order}" {direction}')

        # Add LIMIT if provided
        if "limit" in kwargs:
            try:
                limit_val = int(kwargs["limit"])
                if limit_val > 0:
                    query_parts.append(f"LIMIT {limit_val}")
            except (ValueError, TypeError):
                raise QueryError("Invalid limit")

        # Add OFFSET if provided
        if "offset" in kwargs:
            try:
                offset_val = int(kwargs["offset"])
                if offset_val >= 0:
                    query_parts.append(f"OFFSET {offset_val}")
            except (ValueError, TypeError):
                raise QueryError("Invalid offset")

        return " ".join(query_parts)

    def _validate_sql_query(self, query: str) -> bool:
        """Validate SQL query to prevent injection attacks."""
        dangerous = [
            "drop",
            "delete",
            "insert",
            "update",
            "create",
            "alter",
            "truncate",
            "--",
            "/*",
            "*/",
            ";",
        ]
        query_lower = query.lower()
        return not any(d in query_lower for d in dangerous)

    def store(
        self,
        data: Any,
        key: str,
        schema: Optional[str] = None,
        data_type: Optional[str] = None,
        create_spatial_index: bool = True,
        **kwargs,
    ) -> None:
        """
        Store data in DuckDB with enhanced spatial support.

        Args:
            data: Data to store (DataFrame, GeoDataFrame, etc.)
            key: Table name
            schema: Database schema (defaults to self.schema)
            data_type: Explicit data type (auto-detected if not provided)
            create_spatial_index: Whether to create spatial index for GeoDataFrames
            **kwargs: Additional arguments
        """
        # Input validation
        if not key or not key.strip():
            raise ValueError("Key cannot be empty or contain only whitespace")
        if data is None:
            raise ValueError("Data cannot be None")
        if not isinstance(key, str):
            raise ValueError("Key must be a string")

        # Determine data type (explicit or auto-detected)
        if data_type is None:
            data_type = TypeRegistry.detect_type(data)

        handler = TypeRegistry.get_handler(data_type)
        if handler is None:
            supported = TypeRegistry.get_supported_types()
            raise StorageError(
                f"Unsupported data type: {data_type}. Supported types: {supported}"
            )

        # Get schema name and normalize identifiers
        schema_name = schema or self.schema
        safe_schema = self._normalize_identifier(schema_name)
        safe_table = self._normalize_identifier(key)

        start_time = time.time()
        try:
            # Create schema if needed
            execute_write(
                f'CREATE SCHEMA IF NOT EXISTS "{safe_schema}"',
                name=self.connection_name,
            )

            if data_type == "geodataframe":
                # Enhanced spatial storage path
                prepared = handler.prepare_for_storage(data)
                self._store_spatial_data(
                    prepared["data"],
                    prepared["spatial_metadata"],
                    safe_table,
                    safe_schema,
                    data_type,
                    create_spatial_index,
                    **kwargs,
                )
            else:
                # Regular storage path (works for pandas, pyarrow, and other tabular data)
                prepared_data = handler.prepare_for_storage(data)
                metadata = handler.extract_metadata(data)
                self._store_regular_data(
                    prepared_data, safe_table, safe_schema, data_type, metadata
                )

        except Exception as e:
            if isinstance(e, StorageError):
                raise
            raise StorageError(f"Failed to store data: {str(e)}")
        finally:
            duration = time.time() - start_time
            logger.debug(f"Store operation for '{key}' completed in {duration:.3f}s")

    def retrieve(
        self,
        key: str,
        output_format: Optional[str] = None,
        schema: Optional[str] = None,
        **kwargs,
    ) -> Any:
        """
        Retrieve data with enhanced spatial support.

        Args:
            key: Table name
            output_format: Format to return (defaults to stored type)
            schema: Database schema
            **kwargs: Additional query parameters

        Returns:
            Data in requested format with proper CRS restoration
        """
        # Input validation
        if not key or not key.strip():
            raise ValueError("Key cannot be empty or contain only whitespace")
        if not isinstance(key, str):
            raise ValueError("Key must be a string")

        schema_name = schema or self.schema
        safe_schema = self._normalize_identifier(schema_name)
        safe_table = self._normalize_identifier(key)

        try:
            # Check if this is spatial data by looking for CRS info
            crs_info = self._get_crs_info(safe_table, safe_schema)

            # Retrieve metadata
            metadata_record = self._get_metadata(safe_table, safe_schema)
            if not metadata_record:
                # For spatial data, we can still proceed with CRS info
                if crs_info:
                    data_type = "geodataframe"
                    metadata = {
                        "geometry_column": crs_info.get("geometry_column", "geometry"),
                        "crs": crs_info.get("crs"),
                        "spatial_metadata": {
                            "original_crs": crs_info.get("crs"),
                            "geometry_type": crs_info.get("spatial_type", "UNKNOWN"),
                        },
                    }
                else:
                    raise StorageError(
                        f"No metadata found for {safe_schema}.{safe_table}"
                    )
            else:
                data_type = metadata_record["data_type"]
                metadata = metadata_record["metadata"]

                # Enhance metadata with CRS info if available
                if crs_info and data_type == "geodataframe":
                    metadata.update(
                        {
                            "crs": crs_info.get("crs"),
                            "geometry_column": crs_info.get(
                                "geometry_column", metadata.get("geometry_column")
                            ),
                        }
                    )

            # Build and execute query with spatial considerations
            if data_type == "geodataframe" and crs_info:
                sql = self._build_spatial_retrieve_query(
                    safe_schema, safe_table, crs_info, **kwargs
                )
            else:
                sql = self._build_retrieve_query(safe_schema, safe_table, **kwargs)

            # Execute query and get data in optimal format for the data type
            if data_type == "pyarrow_table":
                # Use DuckDB's native PyArrow export for zero-copy retrieval
                try:
                    result = execute_read(sql, name=self.connection_name)
                    raw_data = result.fetch_arrow_table()  # Direct PyArrow export!

                    if raw_data.num_rows == 0:
                        return raw_data  # Return empty PyArrow table

                except Exception as e:
                    logger.warning(
                        f"Failed to fetch as PyArrow table: {e}, falling back to DataFrame"
                    )
                    raw_data = execute_read(sql, name=self.connection_name).fetchdf()
            else:
                # Standard pandas DataFrame path
                raw_data = execute_read(sql, name=self.connection_name).fetchdf()

                if hasattr(raw_data, "empty") and raw_data.empty:
                    return raw_data  # Return empty DataFrame

            # Get appropriate handler for stored type
            handler = TypeRegistry.get_handler(data_type)
            if handler is None:
                # Fall back to raw data if handler not available
                logger.warning(f"No handler available for data type: {data_type}")
                return raw_data

            # Restore data using handler
            data = handler.restore_from_storage(raw_data, metadata)

            # Convert to requested output format if needed
            if output_format is not None and output_format != data_type:
                data = self._convert_format(data, data_type, output_format)

            return data

        except Exception as e:
            raise StorageError(f"Failed to retrieve data: {str(e)}")

    def _get_crs_info(
        self, table_name: str, schema_name: str
    ) -> Optional[Dict[str, Any]]:
        """Get CRS information from crs_schema table."""
        try:
            sql = """
            SELECT crs, geometry_column, spatial_type
            FROM crs_schema
            WHERE table_name = ? AND schema_name = ?
            """

            result = execute_read(
                sql, (table_name, schema_name), name=self.connection_name
            )
            row = result.fetchone()

            if row:
                return {
                    "crs": row[0],
                    "geometry_column": row[1],
                    "spatial_type": row[2],
                }
        except (ValueError, TypeError) as e:
            logger.debug(f"Invalid CRS data format: {e}")
        except Exception as e:
            logger.warning(f"Could not get CRS info: {e}")

        return None

    def _build_spatial_retrieve_query(
        self, schema: str, table: str, crs_info: Dict[str, Any], **kwargs
    ) -> str:
        """Build SQL query for spatial data retrieval with GEOMETRY handling."""
        geometry_column = crs_info.get("geometry_column", "geometry")
        return self._build_query_with_columns(schema, table, geometry_column, **kwargs)

    def query(self, key: str, query: Optional[str] = None, **kwargs) -> Any:
        """Query data from storage by key and optional query."""
        schema_name = kwargs.get("schema", self.schema)
        safe_schema = self._normalize_identifier(schema_name)
        safe_table = self._normalize_identifier(key)

        if query:
            if not self._validate_sql_query(query):
                raise QueryError("Invalid query")
            sql = query
        else:
            sql = self._build_retrieve_query(safe_schema, safe_table, **kwargs)

        params = kwargs.get("params")
        try:
            if params is not None:
                result = execute_read(sql, params, name=self.connection_name)
            else:
                result = execute_read(sql, name=self.connection_name)
            return result.fetchdf()
        except Exception as e:
            raise QueryError(f"Query failed: {str(e)}")

    def exists(self, key: str, schema: Optional[str] = None) -> bool:
        """Check if data exists in storage."""
        schema_name = schema or self.schema
        safe_schema = self._normalize_identifier(schema_name)
        safe_table = self._normalize_identifier(key)

        sql = """
            SELECT COUNT(*)
            FROM information_schema.tables
            WHERE table_schema = ? AND table_name = ?
        """
        try:
            result = execute_read(
                sql, (safe_schema, safe_table), name=self.connection_name
            )
            count = result.fetchone()
            return count[0] > 0 if count else False
        except Exception:
            return False

    def get_info(self, key: str, schema: Optional[str] = None) -> Dict[str, Any]:
        """Get information about stored data."""
        schema_name = schema or self.schema
        safe_schema = self._normalize_identifier(schema_name)
        safe_table = self._normalize_identifier(key)

        try:
            # Get row count
            result = execute_read(
                f'SELECT COUNT(*) FROM "{safe_schema}"."{safe_table}"',
                name=self.connection_name,
            ).fetchone()
            count = result[0] if result is not None else 0

            # Get column info
            columns = (
                execute_read(
                    f'DESCRIBE "{safe_schema}"."{safe_table}"',
                    name=self.connection_name,
                )
                .fetchdf()
                .to_dict("records")
            )

            # Get metadata
            metadata = self._get_metadata(safe_table, safe_schema)

            return {
                "key": key,
                "rows": count,
                "columns": columns,
                "data_type": metadata["data_type"] if metadata else None,
                "metadata": metadata["metadata"] if metadata else None,
            }
        except Exception as e:
            raise StorageError(f"Failed to get info: {str(e)}")

    # Table management methods
    def create_table(
        self, table_name: str, schema_definition: str, schema: Optional[str] = None
    ) -> Any:
        """Create a table if it doesn't exist."""
        schema_name = schema or self.schema
        safe_table = self._normalize_identifier(table_name)
        safe_schema = self._normalize_identifier(schema_name)

        sql = f'CREATE TABLE IF NOT EXISTS "{safe_schema}"."{safe_table}" ({schema_definition})'
        return execute_write(sql, name=self.connection_name)

    def drop_table(self, table_name: str, schema: Optional[str] = None) -> Any:
        """Drop a table if it exists."""
        schema_name = schema or self.schema
        safe_table = self._normalize_identifier(table_name)
        safe_schema = self._normalize_identifier(schema_name)

        sql = f'DROP TABLE IF EXISTS "{safe_schema}"."{safe_table}"'
        return execute_write(sql, name=self.connection_name)

    def table_exists(self, table_name: str, schema: Optional[str] = None) -> bool:
        """Check if a table exists."""
        schema_name = schema or self.schema
        safe_table = self._normalize_identifier(table_name)
        safe_schema = self._normalize_identifier(schema_name)

        sql = """
            SELECT COUNT(*)
            FROM information_schema.tables
            WHERE table_schema = ? AND table_name = ?
        """
        result = execute_read(sql, (safe_schema, safe_table), name=self.connection_name)
        count = result.fetchone()
        return count[0] > 0 if count else False

    def list_tables(self, schema: Optional[str] = None) -> List[str]:
        """List all tables in a schema."""
        schema_name = schema or self.schema
        safe_schema = self._normalize_identifier(schema_name)

        sql = "SELECT table_name FROM information_schema.tables WHERE table_schema = ?"
        result = execute_read(sql, (safe_schema,), name=self.connection_name)
        df = result.fetchdf()
        return df["table_name"].tolist() if not df.empty else []

    def _store_regular_data(
        self,
        prepared_data: Any,
        table_name: str,
        schema_name: str,
        data_type: str,
        metadata: Dict[str, Any],
    ) -> None:
        """Store regular (non-spatial) data."""
        # Remove existing table if it exists
        execute_write(
            f'DROP TABLE IF EXISTS "{schema_name}"."{table_name}"',
            name=self.connection_name,
        )

        # Store the data
        self.connection.register("temp_data", prepared_data)
        self.connection.execute(
            f'CREATE TABLE "{schema_name}"."{table_name}" AS SELECT * FROM temp_data'
        )
        self.connection.unregister("temp_data")

        # Store metadata
        self._store_metadata(table_name, schema_name, data_type, metadata)

    def _store_spatial_data(
        self,
        prepared_data: Any,
        spatial_metadata: Dict[str, Any],
        table_name: str,
        schema_name: str,
        data_type: str,
        create_spatial_index: bool,
        **kwargs,
    ) -> None:
        """Store spatial data with DuckDB GEOMETRY type and enhanced features."""
        geometry_column = spatial_metadata["geometry_column"]

        try:
            # 1. Register temporary data
            self.connection.register("temp_spatial_data", prepared_data)

            # 2. Create table with GEOMETRY conversion
            self._create_spatial_table(schema_name, table_name, geometry_column)

            # 3. Update CRS schema
            self._update_crs_schema(table_name, schema_name, spatial_metadata)

            # 4. Create spatial index if requested
            if create_spatial_index:
                self._create_spatial_index(table_name, schema_name, geometry_column)

            # 5. Store comprehensive metadata
            combined_metadata = {
                "geometry_column": geometry_column,
                "spatial_metadata": self._serialize_spatial_metadata(spatial_metadata),
            }
            self._store_metadata(table_name, schema_name, data_type, combined_metadata)

            # 6. Log spatial data quality info
            quality_info = self._validate_query_data(
                table_name, schema_name, geometry_column
            )
            logger.info(
                f"Stored spatial table {schema_name}.{table_name}: "
                f"{quality_info['total_rows']} rows, "
                f"{quality_info['valid_geometries']}/{quality_info['non_null_geometries']} valid geometries"
            )

        finally:
            try:
                self.connection.unregister("temp_spatial_data")
            except Exception:
                pass

    def _create_spatial_table(
        self, schema: str, table: str, geometry_column: str
    ) -> None:
        """Create table with native GEOMETRY type."""
        # Remove existing table if it exists
        execute_write(
            f'DROP TABLE IF EXISTS "{schema}"."{table}"', name=self.connection_name
        )

        create_sql = f"""
        CREATE TABLE "{schema}"."{table}" AS
        SELECT
            *,
            ST_GeomFromWKB({geometry_column}_wkb) AS {geometry_column}
        FROM temp_spatial_data
        WHERE {geometry_column}_wkb IS NOT NULL
        """

        execute_write(create_sql, name=self.connection_name)

        # Clean up temporary WKB column
        try:
            execute_write(
                f'ALTER TABLE "{schema}"."{table}" DROP COLUMN {geometry_column}_wkb',
                name=self.connection_name,
            )
        except Exception as e:
            logger.warning(f"Could not drop temporary WKB column: {e}")

    def _update_crs_schema(
        self, table_name: str, schema_name: str, spatial_metadata: Dict[str, Any]
    ) -> None:
        """Update CRS schema with spatial metadata."""
        try:
            # Ensure CRS schema exists
            ensure_schema(self.connection, "crs_metadata")

            crs_string = spatial_metadata.get("original_crs")
            geometry_column = spatial_metadata["geometry_column"]
            spatial_type = spatial_metadata.get("geometry_type", "UNKNOWN")

            # Handle None CRS values by using a default string
            if crs_string is None:
                crs_string = "UNKNOWN"

            upsert_sql = """
            INSERT INTO crs_schema
                (table_name, schema_name, crs, geometry_column, spatial_type, updated_at)
            VALUES (?, ?, ?, ?, ?, NOW())
            ON CONFLICT (table_name, schema_name) DO UPDATE SET
                crs = EXCLUDED.crs,
                geometry_column = EXCLUDED.geometry_column,
                spatial_type = EXCLUDED.spatial_type,
                updated_at = NOW()
            """

            execute_write(
                upsert_sql,
                (table_name, schema_name, crs_string, geometry_column, spatial_type),
                name=self.connection_name,
            )

        except (ValueError, TypeError) as e:
            logger.warning(f"Invalid CRS metadata format: {e}")
        except Exception as e:
            logger.error(f"Failed to update CRS schema: {e}")
            raise

    def _create_spatial_index(
        self, table_name: str, schema_name: str, geometry_column: str
    ) -> None:
        """Create spatial index using DuckDB's R-tree indexing."""
        index_name = f"idx_{table_name}_{geometry_column}_spatial"

        try:
            # Create R-tree spatial index
            index_sql = f"""
            CREATE INDEX {index_name}
            ON "{schema_name}"."{table_name}"
            USING rtree({geometry_column})
            """

            execute_write(index_sql, name=self.connection_name)
            logger.info(f"Created spatial index {index_name}")

            # Verify index was created successfully
            if self._verify_spatial_index(table_name, schema_name, geometry_column):
                logger.info(f"Spatial index {index_name} is functional")
            else:
                logger.warning(f"Spatial index {index_name} may not be functional")

        except Exception as e:
            logger.warning(f"Failed to create spatial index {index_name}: {e}")

    def _verify_spatial_index(
        self, table_name: str, schema_name: str, geometry_column: str
    ) -> bool:
        """Verify that spatial index was created and is functional."""
        try:
            # Check if index exists in system tables
            check_sql = """
            SELECT COUNT(*) FROM sqlite_master
            WHERE type='index' AND tbl_name = ? AND name LIKE '%spatial%'
            """

            result = execute_read(check_sql, (table_name,), name=self.connection_name)
            count = result.fetchone()

            return count[0] > 0 if count else False

        except Exception as e:
            logger.debug(f"Failed to verify spatial index: {e}")
            return False

    def _validate_query_data(
        self, table_name: str, schema_name: str, geometry_column: str
    ) -> Dict[str, Any]:
        """Validate spatial data quality and provide diagnostics."""
        # Enhanced parameter validation
        if not table_name or not table_name.strip():
            raise ValueError("Table name cannot be empty or contain only whitespace")
        if not schema_name or not schema_name.strip():
            raise ValueError("Schema name cannot be empty or contain only whitespace")
        if not geometry_column or not geometry_column.strip():
            raise ValueError(
                "Geometry column name cannot be empty or contain only whitespace"
            )
        try:
            validation_sql = f"""
            SELECT
                COUNT(*) as total_rows,
                COUNT({geometry_column}) as non_null_geoms,
                COUNT(*) - COUNT({geometry_column}) as null_geoms,
                COUNT(CASE WHEN ST_IsValid({geometry_column}) THEN 1 END) as valid_geoms,
                COUNT(CASE WHEN NOT ST_IsValid({geometry_column}) THEN 1 END) as invalid_geoms
            FROM "{schema_name}"."{table_name}"
            """

            result = execute_read(validation_sql, name=self.connection_name).fetchone()

            return {
                "total_rows": result[0] if result else 0,
                "non_null_geometries": result[1] if result else 0,
                "null_geometries": result[2] if result else 0,
                "valid_geometries": result[3] if result else 0,
                "invalid_geometries": result[4] if result else 0,
                "data_quality_score": (result[3] / result[1])
                if result and result[1] > 0
                else 0,
            }

        except Exception as e:
            logger.warning(f"Failed to validate spatial data: {e}")
            return {
                "total_rows": 0,
                "non_null_geometries": 0,
                "null_geometries": 0,
                "valid_geometries": 0,
                "invalid_geometries": 0,
                "data_quality_score": 0,
            }

    def _serialize_spatial_metadata(
        self, spatial_metadata: Dict[str, Any], depth: int = 0
    ) -> Dict[str, Any]:
        """
        Serialize spatial metadata for JSON storage, handling numpy types.

        Args:
            spatial_metadata: Metadata dictionary to serialize
            depth: Current recursion depth (max 10 to prevent infinite recursion)

        Returns:
            Serialized metadata dictionary
        """
        if depth > 10:
            logger.warning(
                "Maximum recursion depth reached in spatial metadata serialization"
            )
            return {"error": "Maximum recursion depth exceeded"}

        serialized = {}
        for key, value in spatial_metadata.items():
            if hasattr(value, "item"):  # numpy scalar
                serialized[key] = value.item()
            elif isinstance(value, (int, float, str, bool, type(None))):
                serialized[key] = value
            elif isinstance(value, dict):
                serialized[key] = self._serialize_spatial_metadata(value, depth + 1)
            else:
                # Convert to string as fallback
                serialized[key] = str(value)
        return serialized
