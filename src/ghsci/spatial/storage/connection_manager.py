"""
DuckDB Connection Manager - Singleton Pattern

Provides centralized DuckDB connection management across the project.
Supports a single connection for all operations.
This is the SINGLE source of truth for all DuckDB connections in the project.
"""

import threading
import logging
import os
from typing import Optional, Dict, Any, List
from pathlib import Path

logger = logging.getLogger(__name__)

class DuckDBConnectionManager:
    """
    Singleton DuckDB connection manager.
    
    Manages a single DuckDB connection for all operations.
    This is the ONLY way to create DuckDB connections in the project.
    """
    
    _instance = None
    _lock = threading.Lock()
    
    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance
    
    def __init__(self, db_path: Optional[str] = None, **config):
        if self._initialized:
            return
        with self._lock:
            if self._initialized:
                return
            self._initialized = True
            self._db_path = db_path or ":memory:"
            self._config = config
            self._connection = None
            self.max_memory = config.get('max_memory', '8GB')
            self.threads = config.get('threads', 4)
            self.auto_load_spatial = config.get('auto_load_spatial', True)
            self.auto_load_geoarrow = config.get('auto_load_geoarrow', True)
            self.connection_timeout = config.get('connection_timeout', 30)
            self._closed = False
            self._initialization_error = None
            if self._db_path != ":memory:":
                self._ensure_db_directory()
            logger.info(f"DuckDB Connection Manager initialized with path: {self._db_path}")
    
    def _ensure_db_directory(self):
        try:
            db_path = Path(self._db_path)
            if db_path.suffix:
                db_path.parent.mkdir(parents=True, exist_ok=True)
            else:
                db_path.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning(f"Could not ensure database directory exists: {e}")
    
    @property
    def db_path(self) -> str:
        return self._db_path
    
    @property
    def is_closed(self) -> bool:
        return self._closed
    
    @property
    def has_initialization_error(self) -> bool:
        return self._initialization_error is not None
    
    def get_connection(self):
        if self._closed:
            raise RuntimeError("Connection manager is closed")
        if self._initialization_error:
            raise RuntimeError(f"Connection manager has initialization error: {self._initialization_error}")
        if self._connection is None:
            try:
                self._connection = self._create_connection()
                logger.info("DuckDB connection created")
            except Exception as e:
                self._initialization_error = str(e)
                raise RuntimeError(f"Failed to create DuckDB connection: {e}")
        return self._connection
    
    def _create_connection(self):
        try:
            import duckdb
            connection = duckdb.connect(self._db_path)
            connection.execute(f"SET memory_limit='{self.max_memory}'")
            connection.execute(f"SET threads={self.threads}")
            if self.auto_load_spatial:
                try:
                    connection.execute("INSTALL spatial")
                    connection.execute("LOAD spatial")
                    logger.debug("Spatial extension loaded for this connection")
                except Exception as e:
                    logger.warning(f"Could not load spatial extension: {e}")
            if self.auto_load_geoarrow and self.auto_load_spatial:
                try:
                    connection.execute("CALL register_geoarrow_extensions()")
                    logger.debug("GeoArrow extensions registered for this connection")
                except Exception as e:
                    logger.warning(f"Could not register GeoArrow extensions: {e}")
            elif self.auto_load_geoarrow and not self.auto_load_spatial:
                logger.warning("GeoArrow extensions require spatial extension to be loaded first")
            return connection
        except ImportError:
            raise ImportError("duckdb required. Install with: pip install duckdb")
        except Exception as e:
            raise RuntimeError(f"Failed to create DuckDB connection: {str(e)}")
    
    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._connection is not None:
            try:
                self._connection.close()
                self._connection = None
                logger.info("DuckDB connection closed")
            except Exception as e:
                logger.warning(f"Error closing DuckDB connection: {e}")
    
    def get_connection_stats(self) -> Dict[str, Any]:
        return {
            'db_path': self._db_path,
            'connection_active': self._connection is not None,
            'extensions_configured': {
                'auto_load_spatial': self.auto_load_spatial,
                'auto_load_geoarrow': self.auto_load_geoarrow
            },
            'configuration': {
                'max_memory': self.max_memory,
                'threads': self.threads
            },
            'is_closed': self._closed,
            'has_initialization_error': self.has_initialization_error,
            'initialization_error': self._initialization_error
        }
    
    def execute(self, sql: str, parameters: Optional[tuple] = None):
        connection = self.get_connection()
        if parameters:
            return connection.execute(sql, parameters)
        else:
            return connection.execute(sql)
    
    def execute_write(self, sql: str, parameters: Optional[tuple] = None):
        """Execute a write operation."""
        return self.execute(sql, parameters)
    
    def execute_read(self, sql: str, parameters: Optional[tuple] = None):
        """Execute a read operation."""
        return self.execute(sql, parameters)
    
    def __enter__(self):
        return self
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
    
    def __del__(self):
        try:
            if not self._closed:
                self.close()
        except:
            pass

# Global instance for easy access
_connection_manager: Optional[DuckDBConnectionManager] = None

def get_connection_manager(db_path: Optional[str] = None, **config) -> DuckDBConnectionManager:
    global _connection_manager
    if _connection_manager is None:
        _connection_manager = DuckDBConnectionManager(db_path, **config)
    return _connection_manager

def close_connection_manager():
    global _connection_manager
    if _connection_manager is not None:
        _connection_manager.close()
        _connection_manager = None
        # Reset the singleton instance for testing purposes
        DuckDBConnectionManager._instance = None

def execute_write(sql: str, parameters: Optional[tuple] = None):
    manager = get_connection_manager()
    return manager.execute(sql, parameters)

def execute_read(sql: str, parameters: Optional[tuple] = None):
    manager = get_connection_manager()
    return manager.execute(sql, parameters)

def get_connection():
    manager = get_connection_manager()
    return manager.get_connection()

def create_table(table_name: str, schema: str):
    sql = "CREATE TABLE IF NOT EXISTS " + table_name + " (" + schema + ")"
    return execute_write(sql)

def drop_table(table_name: str):
    sql = "DROP TABLE IF EXISTS " + table_name
    return execute_write(sql)

def table_exists(table_name: str) -> bool:
    sql = """
        SELECT COUNT(*) 
        FROM information_schema.tables 
        WHERE table_name = ?
    """
    result = execute_read(sql, (table_name,))
    count = result.fetchone()
    return count[0] > 0 if count else False

def list_tables() -> List[str]:
    sql = "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    result = execute_read(sql)
    df = result.fetchdf()
    return df['table_name'].tolist() if not df.empty else [] 