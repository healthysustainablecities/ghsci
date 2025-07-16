import duckdb
from duckdb import DuckDBPyConnection
from threading import Lock
from typing import Optional

from ghsci.settings import core_config

class DuckDBConnection:
    """
    Singleton for managing a single DuckDB connection across the project.
    This class is intended for general-purpose and write connections.
    For parallel read-only analytics, consider creating separate connections as needed.

    Usage:
        from ghsci.spatial.db.connection import DuckDBConnection
        conn = DuckDBConnection().conn
    The connection always has the spatial extension installed and loaded.
    """
    _instance = None
    _lock = Lock()
    _conn: Optional[DuckDBPyConnection] = None

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    try:
                        db_url = core_config.db_url
                        cls._conn = duckdb.connect(db_url)
                        cls._conn.execute("INSTALL spatial; LOAD spatial;")
                        cls._conn.execute("CALL register_geoarrow_extensions()")
                    except Exception as e:
                        raise RuntimeError(f"Failed to connect to DuckDB: {e}")
        return cls._instance

    @property
    def conn(self) -> DuckDBPyConnection:
        """
        Return the DuckDB connection instance.
        Returns:
            DuckDBPyConnection: The DuckDB connection object.
        The connection always has the spatial extension installed and loaded.
        """
        if self._conn is None:
            try:
                db_url = core_config.db_url
                self._conn = duckdb.connect(db_url)
                self._conn.execute("INSTALL spatial; LOAD spatial;")
            except Exception as e:
                raise RuntimeError(f"Failed to connect to DuckDB: {e}")
        return self._conn

    def close(self) -> None:
        """
        Close the DuckDB connection and reset the singleton's connection instance.
        This is optional and typically only needed for explicit resource management.
        """
        if self._conn is not None:
            self._conn.close()
            self._conn = None



