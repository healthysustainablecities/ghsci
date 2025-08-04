"""
DuckDB Connection Manager - Connection Pool Pattern

Manages DuckDB connections with configurable parameters and resource handling.
"""

import logging
import contextlib
from typing import Optional, Dict, Any, List, Iterator, Callable, TypeVar
from pathlib import Path
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Connection parameters constants
DEFAULT_MAX_MEMORY = '8GB'
DEFAULT_THREADS = 4
DEFAULT_AUTO_LOAD_SPATIAL = True
DEFAULT_AUTO_LOAD_GEOARROW = True
DEFAULT_CONNECTION_TIMEOUT = 30

# Type variable for generics
T = TypeVar('T')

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
            
        if not isinstance(self.connection_timeout, (int, float)) or self.connection_timeout <= 0:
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
        """Create connection based on configuration."""
        try:
            import duckdb
            
            config = self._configs[name]
            connection = duckdb.connect(config.db_url)
            
            # Apply configuration settings
            connection.execute(f"SET memory_limit='{config.max_memory}'")
            connection.execute(f"SET threads={config.threads}")
            
            # Load spatial extension if configured
            if config.auto_load_spatial:
                try:
                    connection.execute("INSTALL spatial")
                    connection.execute("LOAD spatial")
                    logger.debug(f"Spatial extension loaded for connection '{name}'")
                except Exception as e:
                    logger.warning(f"Could not load spatial extension: {e}")
            
            # Load GeoArrow extensions if configured
            if config.auto_load_geoarrow and config.auto_load_spatial:
                try:
                    connection.execute("CALL register_geoarrow_extensions()")
                    logger.debug(f"GeoArrow extensions registered")
                except Exception as e:
                    logger.warning(f"Could not register GeoArrow extensions: {e}")
            
            logger.info(f"Created connection '{name}'")
            return connection
            
        except ImportError:
            raise ImportError("duckdb required. Install with: pip install duckdb")
        except Exception as e:
            raise RuntimeError(f"Failed to create connection: {e}")
    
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
    
    def execute(self, sql: str, parameters: Optional[tuple] = None, name: str = "default") -> Any:
        """Execute SQL on specified connection."""
        conn = self.get_connection(name)
        if parameters:
            return conn.execute(sql, parameters)
        return conn.execute(sql)
    
    def __enter__(self) -> 'ConnectionPool':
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


def execute(sql: str, parameters: Optional[tuple] = None, name: str = "default") -> Any:
    """Execute SQL statement."""
    return _pool.execute(sql, parameters, name)


def execute_write(sql: str, parameters: Optional[tuple] = None, name: str = "default") -> Any:
    """Execute write operation."""
    return execute(sql, parameters, name)


def execute_read(sql: str, parameters: Optional[tuple] = None, name: str = "default") -> Any:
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

