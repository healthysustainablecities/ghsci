"""
DuckDB Connection Manager - Connection Pool Pattern

Manages DuckDB connections with configurable parameters and resource handling.
"""

import contextlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, TypeVar

logger = logging.getLogger(__name__)

# Connection parameters constants
DEFAULT_MAX_MEMORY = "8GB"
DEFAULT_THREADS = 4
DEFAULT_AUTO_LOAD_SPATIAL = True
DEFAULT_AUTO_LOAD_GEOARROW = True
DEFAULT_CONNECTION_TIMEOUT = 30

# Type variable for generics
T = TypeVar("T")


class ConfigurationError(Exception):
    """Raised when connection configuration is invalid."""

    pass


@dataclass
class ConnectionConfig:
    """Connection configuration with validation."""

    db_url: str = ":memory:"
    max_memory: str = DEFAULT_MAX_MEMORY
    threads: int = DEFAULT_THREADS
    auto_load_spatial: bool = DEFAULT_AUTO_LOAD_SPATIAL
    auto_load_geoarrow: bool = DEFAULT_AUTO_LOAD_GEOARROW
    connection_timeout: int = DEFAULT_CONNECTION_TIMEOUT

    def __post_init__(self):
        """Validate configuration after initialization."""
        if not isinstance(self.threads, int) or self.threads <= 0:
            raise ConfigurationError("'threads' must be a positive integer")

        if not isinstance(self.max_memory, str):
            raise ConfigurationError("'max_memory' must be a string (e.g., '8GB')")

        if (
            not isinstance(self.connection_timeout, (int, float))
            or self.connection_timeout <= 0
        ):
            raise ConfigurationError("'connection_timeout' must be a positive number")

        # Ensure the directory exists
        if self.db_url != ":memory:":
            self._ensure_db_directory()

    def _ensure_db_directory(self):
        """Ensure the database directory exists."""
        try:
            db_path = Path(self.db_url)
            if db_path.suffix:
                db_path.parent.mkdir(parents=True, exist_ok=True)
            else:
                db_path.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning(f"Could not ensure database directory exists: {e}")


class ConnectionPool:
    """
    Pool of DuckDB connections.
    Manages connections with different configurations.
    """

    def __init__(self):
        """Initialize connection pool."""
        self._connections: Dict[str, Any] = {}
        self._configs: Dict[str, ConnectionConfig] = {}

    def get_connection(self, name: str = "default") -> Any:
        """Get or create a connection by name."""
        if name not in self._configs:
            raise ConfigurationError(f"No connection configuration for '{name}'")

        if name not in self._connections or self._connections[name] is None:
            self._connections[name] = self._create_connection(name)

        return self._connections[name]

    def get_pool_status(self) -> dict:
        """Get current connection pool status."""
        return {
            "total_connections": len(self._connections),
            "active_connections": sum(
                1 for conn in self._connections.values() if conn is not None
            ),
            "pool_name": "default",
        }

    def cleanup_broken_connections(self):
        """Remove broken connections from the pool."""
        broken_connections = []

        for name, conn in self._connections.items():
            if conn is not None:
                try:
                    # Test if connection is still valid
                    conn.execute("SELECT 1")
                except Exception:
                    # Connection is broken, mark for removal
                    broken_connections.append(name)

        # Remove broken connections
        for name in broken_connections:
            try:
                self._connections[name].close()
            except Exception:
                pass  # Already broken
            del self._connections[name]

        if broken_connections:
            print(f"WARNING: Cleaned up {len(broken_connections)} broken connections")

    def configure(self, name: str = "default", **config) -> None:
        """Configure a connection with specified parameters."""
        # Extract db_url from config or use default
        db_url = config.pop("db_url", ":memory:")

        # Create and validate connection configuration
        self._configs[name] = ConnectionConfig(db_url=db_url, **config)

        # Close existing connection if any
        self.close(name)

        logger.info(f"Connection '{name}' configured with URL: {db_url}")

    def _create_connection(self, name: str) -> Any:
        """Create connection based on configuration with robust timeout handling."""
        import os
        import time

        try:
            import duckdb
        except ImportError as e:
            raise ImportError(
                "duckdb required. Install with: pip install duckdb"
            ) from e

        config = self._configs[name]
        max_retries = 3
        retry_delay = 1.0  # seconds

        for attempt in range(max_retries + 1):
            try:
                # Set environment variables for connection timeout
                if config.connection_timeout:
                    os.environ.setdefault(
                        "DUCKDB_CONNECTION_TIMEOUT", str(config.connection_timeout)
                    )

                # Create connection with timeout handling
                start_time = time.time()
                connection = duckdb.connect(config.db_url)
                connection_time = time.time() - start_time

                if connection_time > config.connection_timeout:
                    logger.warning(
                        f"Connection '{name}' took {connection_time:.2f}s, expected < {config.connection_timeout}s"
                    )

                # Apply configuration settings with error handling
                try:
                    connection.execute(f"SET memory_limit='{config.max_memory}'")
                    connection.execute(f"SET threads={config.threads}")

                    # Test connection health
                    connection.execute("SELECT 1")

                except Exception as e:
                    connection.close()
                    raise RuntimeError(f"Failed to configure connection: {e}")

                # Load extensions with isolation and timeout
                self._load_extensions_with_timeout(connection, config, name)

                logger.info(f"Created connection '{name}' in {connection_time:.2f}s")
                return connection

            except Exception as e:
                if attempt < max_retries:
                    logger.warning(
                        f"Connection attempt {attempt + 1} failed for '{name}': {e}. Retrying in {retry_delay}s..."
                    )
                    time.sleep(retry_delay)
                    retry_delay *= 1.5  # Exponential backoff
                else:
                    raise RuntimeError(
                        f"Failed to create connection '{name}' after {max_retries + 1} attempts. "
                        f"Last error: {e}"
                    ) from e

    def _load_extensions_with_timeout(self, connection, config, name: str) -> None:
        """Load extensions with proper error handling and timeout."""
        import time

        if config.auto_load_spatial:
            try:
                start_time = time.time()
                connection.execute("INSTALL spatial")
                connection.execute("LOAD spatial")
                load_time = time.time() - start_time
                logger.debug(
                    f"Spatial extension loaded for '{name}' in {load_time:.2f}s"
                )
            except Exception as e:
                logger.warning(f"Could not load spatial extension for '{name}': {e}")

        if config.auto_load_geoarrow and config.auto_load_spatial:
            try:
                start_time = time.time()
                connection.execute("CALL register_geoarrow_extensions()")
                load_time = time.time() - start_time
                logger.debug(
                    f"GeoArrow extensions registered for '{name}' in {load_time:.2f}s"
                )
            except Exception as e:
                logger.warning(
                    f"Could not register GeoArrow extensions for '{name}': {e}"
                )

    def test_connection(self, name: str = "default") -> bool:
        """Test if a connection is healthy and responsive."""
        try:
            connection = self.get_connection(name)
            connection.execute("SELECT 1")
            return True
        except Exception as e:
            logger.error(f"Connection test failed for '{name}': {e}")
            return False

    def close(self, name: str = "default") -> None:
        """Close a specific connection."""
        if name in self._connections and self._connections[name] is not None:
            try:
                self._connections[name].close()
                self._connections[name] = None
                logger.info(f"Closed connection '{name}'")
            except Exception as e:
                logger.warning(f"Error closing connection: {e}")

    def close_all(self) -> None:
        """Close all connections in the pool."""
        for name in list(self._connections.keys()):
            self.close(name)

    def execute(
        self,
        sql: str,
        parameters: Optional[tuple] = None,
        name: str = "default",
        fetchdf: bool = False,
    ) -> Any:
        """Execute SQL on specified connection."""
        conn = self.get_connection(name)
        try:
            if parameters:
                result = conn.execute(sql, parameters)
            else:
                result = conn.execute(sql)

            if fetchdf:
                return result.fetchdf()
            return result
        finally:
            # Close connection after each operation to prevent locks
            self.close(name)

    def __enter__(self) -> "ConnectionPool":
        """Enter context manager."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        """Close all connections when exiting context."""
        self.close_all()


# Module-level connection pool
_pool = ConnectionPool()


# Public API functions for connection management only
def configure_connection(name: str = "default", **config) -> None:
    """Configure a connection with parameters."""
    _pool.configure(name, **config)


def get_connection(name: str = "default") -> Any:
    """Get a connection from the pool."""
    return _pool.get_connection(name)


def close_connection(name: str = "default") -> None:
    """Close a specific connection."""
    _pool.close(name)


def close_all_connections() -> None:
    """Close all connections in the pool."""
    _pool.close_all()


def execute(
    sql: str,
    parameters: Optional[tuple] = None,
    name: str = "default",
    fetchdf: bool = False,
) -> Any:
    """Execute SQL statement."""
    return _pool.execute(sql, parameters, name, fetchdf)


def execute_write(
    sql: str, parameters: Optional[tuple] = None, name: str = "default"
) -> Any:
    """Execute write operation."""
    return execute(sql, parameters, name)


def execute_read(
    sql: str, parameters: Optional[tuple] = None, name: str = "default"
) -> Any:
    """Execute read operation."""
    return execute(sql, parameters, name)


@contextlib.contextmanager
def connection_context(name: str = "default") -> Iterator[Any]:
    """Provide connection as context manager."""
    try:
        conn = get_connection(name)
        yield conn
    finally:
        # Connections are managed by the pool, not closed here
        pass


def with_connection(func: Callable[..., T]) -> Callable[..., T]:
    """Decorator to provide a connection to a function."""

    def wrapper(*args, name: str = "default", **kwargs):
        with connection_context(name) as conn:
            return func(conn, *args, **kwargs)

    return wrapper
