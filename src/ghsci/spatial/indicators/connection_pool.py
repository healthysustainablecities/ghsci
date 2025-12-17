"""Production-ready thread-local connection pool for DuckDB spatial databases.

This module provides industry-standard connection pooling following DuckDB's
official best practices for multi-threaded spatial applications.

Key Features:
- Thread-local storage (one connection per thread per database path)
- Spatial extension pre-configuration
- Connection health monitoring
- Automatic resource cleanup
- Production-ready error handling
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import threading
from pathlib import Path
from typing import Dict, Optional

import duckdb

from ghsci.db.conn import configure_duckdb_connection

from .exceptions import ConnectionError

logger = logging.getLogger(__name__)


class DuckDBConnectionPool:
    """
    Production-ready thread-local connection pool for DuckDB spatial databases.

    Industry-standard implementation following DuckDB best practices:
    - Thread-local connections (one per thread per database path)
    - Pre-configured for spatial workloads (spatial extension, timezone, threads)
    - Automatic resource cleanup
    - Connection health monitoring

    Thread Safety:
    - Each thread gets its own connection via thread-local storage
    - DuckDB connections are not thread-safe, so this pattern is required
    - Follows the same pattern as DatabaseManager and VectorTileService

    Usage:
        pool = DuckDBConnectionPool()
        conn = pool.get_connection("/path/to/db.duckdb", read_only=True)
        # Use connection...
        # Connection automatically reused on next call in same thread
    """

    _instance: Optional[DuckDBConnectionPool] = None
    _lock = threading.Lock()

    def __new__(cls):
        """Singleton pattern - single pool instance for entire application."""
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._pools: Dict[str, threading.local] = {}
                    cls._instance._pool_locks: Dict[str, threading.Lock] = {}
        return cls._instance

    def _get_thread_local_storage(self, db_path: str) -> threading.local:
        """Get or create thread-local storage for a database path."""
        if db_path not in self._pools:
            with self._lock:
                if db_path not in self._pools:
                    self._pools[db_path] = threading.local()
                    self._pool_locks[db_path] = threading.Lock()
        return self._pools[db_path]

    def _configure_connection(
        self, conn: duckdb.DuckDBPyConnection, read_only: bool
    ) -> None:
        """
        Configure connection for spatial workloads (industry best practices).

        Configures:
        - Spatial extension (required for spatial queries)
        - Timezone (UTC for consistency)
        - Thread count (optimized for system resources)
        - Memory settings (if needed)
        """
        try:
            # Base spatial + GeoArrow configuration shared across the codebase
            configure_duckdb_connection(conn, spatial=True, enable_geoarrow=True)

            # Configure thread count for optimal performance
            # DuckDB recommends 1-4GB memory per thread
            # Default to CPU count, but allow override via environment
            try:
                threads = int(os.environ.get("DUCKDB_THREADS", 0))
            except (ValueError, TypeError):
                threads = 0

            if threads <= 0:
                # Auto-detect: use CPU count, but cap at reasonable limit
                threads = min(multiprocessing.cpu_count(), 8)  # Cap at 8 for stability

            if threads > 0:
                conn.execute(f"PRAGMA threads={threads};")
                logger.debug(f"Configured DuckDB connection with {threads} threads")

            # Additional spatial-specific optimizations
            # Note: Some PRAGMA settings may not be available in all DuckDB versions
            # These are optional optimizations and failures are non-critical
            try:
                # Enable spatial index usage if available (DuckDB spatial extension feature)
                conn.execute("PRAGMA enable_spatial_index=true;")
            except (duckdb.CatalogException, duckdb.ParserException):
                # PRAGMA not supported in this DuckDB version, ignore
                pass
            except Exception as e:
                # Log but don't fail - this is an optimization, not a requirement
                logger.debug(f"Could not enable spatial index optimization: {e}")

        except duckdb.CatalogException as e:
            # Extension installation/loading errors
            logger.error(f"Failed to load spatial extension: {e}")
            raise ConnectionError(
                f"Failed to configure spatial connection: spatial extension required. {e}"
            ) from e
        except Exception as e:
            logger.error(f"Failed to configure DuckDB connection: {e}")
            raise ConnectionError(f"Failed to configure spatial connection: {e}") from e

    def _open_connection(
        self, db_path: str, read_only: bool
    ) -> duckdb.DuckDBPyConnection:
        """
        Open a new DuckDB connection with spatial configuration.

        Args:
            db_path: Path to DuckDB database file
            read_only: Whether connection should be read-only

        Returns:
            Configured DuckDB connection ready for spatial operations
        """
        db_path_str = str(Path(db_path).resolve())

        # Handle database file existence based on read-only mode
        # For read-only: file must exist
        # For read-write: file will be created if it doesn't exist
        db_path_obj = Path(db_path_str)
        if read_only:
            if not db_path_obj.exists():
                raise ConnectionError(
                    f"Database file not found for read-only connection: {db_path_str}"
                )
            # Ensure it's actually a file (not a directory)
            if not db_path_obj.is_file():
                raise ConnectionError(f"Database path is not a file: {db_path_str}")

        # Create connection
        # DuckDB will create the file if it doesn't exist (for read-write mode)
        try:
            conn = duckdb.connect(database=db_path_str, read_only=read_only)
        except duckdb.IOException as e:
            raise ConnectionError(
                f"IO error connecting to database {db_path_str}: {e}"
            ) from e
        except Exception as e:
            raise ConnectionError(
                f"Failed to connect to database {db_path_str}: {e}"
            ) from e

        # Configure for spatial workloads
        self._configure_connection(conn, read_only)

        logger.debug(
            f"Created new DuckDB connection for {db_path_str} "
            f"(read_only={read_only}, thread={threading.current_thread().name})"
        )

        return conn

    def _verify_connection_health(self, conn: duckdb.DuckDBPyConnection) -> bool:
        """
        Verify that a connection is still alive and functional.

        Args:
            conn: DuckDB connection to verify

        Returns:
            True if connection is healthy, False otherwise
        """
        try:
            # Execute a simple query to verify connection is alive
            conn.execute("SELECT 1").fetchone()
            return True
        except Exception as e:
            # Log the exception for debugging - helps diagnose why connections fail
            logger.debug(
                f"Connection health check failed: {type(e).__name__}: {e}",
                exc_info=True,
            )
            return False

    def get_connection(
        self, db_path: str, read_only: bool = True
    ) -> duckdb.DuckDBPyConnection:
        """
        Get or create thread-local connection for database path.

        This is the main entry point. Connections are reused within the same thread,
        eliminating connection overhead for spatial queries.

        Args:
            db_path: Path to DuckDB database file (can be absolute or relative)
            read_only: Whether connection should be read-only (default: True)

        Returns:
            Thread-local DuckDB connection, configured for spatial operations

        Raises:
            ConnectionError: If connection cannot be established or configured
        """
        # Normalize path for consistent key
        db_path_normalized = str(Path(db_path).resolve())

        # Get thread-local storage for this database path
        tls = self._get_thread_local_storage(db_path_normalized)
        # Get lock for this database path (must exist after _get_thread_local_storage)
        pool_lock = self._pool_locks[db_path_normalized]

        # Check if thread already has a connection
        conn = getattr(tls, "conn", None)

        if conn is None:
            # Double-check locking pattern (thread-safe)
            with pool_lock:
                conn = getattr(tls, "conn", None)
                if conn is None:
                    conn = self._open_connection(db_path_normalized, read_only)
                    tls.conn = conn
                    # Note: Thread-local storage automatically cleans up when thread ends
                    # No need for explicit hooks (Python's threading.local handles this)

        # Verify connection is still alive (critical for production reliability)
        if not self._verify_connection_health(conn):
            # Connection is dead, create a new one
            # Note: The actual exception is logged at debug level in _verify_connection_health
            logger.warning(
                f"Connection health check failed for {db_path_normalized}, "
                f"recreating connection (thread={threading.current_thread().name}). "
                f"Enable debug logging to see the underlying exception."
            )
            with pool_lock:
                # Double-check another thread didn't already recreate it
                existing_conn = getattr(tls, "conn", None)
                if existing_conn is conn:  # Still the same dead connection
                    try:
                        old_conn = existing_conn
                        try:
                            old_conn.close()
                        except Exception:
                            pass
                    finally:
                        conn = self._open_connection(db_path_normalized, read_only)
                        tls.conn = conn
                else:
                    # Another thread already recreated it, use the new one
                    conn = existing_conn
                    if not self._verify_connection_health(conn):
                        # New connection is also dead, try once more
                        try:
                            conn.close()
                        except Exception:
                            pass
                        conn = self._open_connection(db_path_normalized, read_only)
                        tls.conn = conn

        return conn

    def close_connection(self, db_path: str) -> None:
        """
        Explicitly close connection for current thread and database path.

        Useful for cleanup or when connection needs to be refreshed.

        Args:
            db_path: Path to database whose connection should be closed
        """
        db_path_normalized = str(Path(db_path).resolve())
        if db_path_normalized in self._pools:
            tls = self._pools[db_path_normalized]
            conn = getattr(tls, "conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                finally:
                    tls.conn = None

    def close_all(self) -> None:
        """Close all connections for current thread across all databases."""
        for db_path in list(self._pools.keys()):
            self.close_connection(db_path)

    @property
    def active_connections_count(self) -> int:
        """Get count of active connections in current thread (for monitoring)."""
        count = 0
        for tls in self._pools.values():
            if getattr(tls, "conn", None) is not None:
                count += 1
        return count
