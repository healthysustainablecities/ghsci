from __future__ import annotations

import logging
import threading
from typing import Any, List, Optional, Tuple, Union

import duckdb

# Hardcoded writer acquire timeout (seconds)
WRITER_ACQUIRE_TIMEOUT: float = 10.0

logger = logging.getLogger(__name__)


def configure_duckdb_connection(
    conn: duckdb.DuckDBPyConnection,
    *,
    spatial: bool = False,
    enable_geoarrow: bool = False,
) -> None:
    """
    Configure a DuckDB connection with common settings.

    Args:
        conn: DuckDB connection to configure
        spatial: If True, enable spatial extension for spatial workloads
        enable_geoarrow: If True, register GeoArrow extensions (requires spatial)
    """
    # Always standardize timezone handling
    conn.execute("SET TimeZone='UTC';")

    if spatial:
        # Install/load spatial extension; ignore "already installed" catalog errors
        try:
            conn.execute("INSTALL spatial;")
        except duckdb.CatalogException:
            pass
        conn.execute("LOAD spatial;")

        if enable_geoarrow:
            # Enable GeoArrow extension for geometry interop
            conn.execute("CALL register_geoarrow_extensions();")


class DatabaseManager:
    """
    Manages access to the **global orchestration** DuckDB database.

    Architecture decision (industry-standard):
    - Orchestration metadata (projects/jobs/runs/tasks/artifacts) lives in ONE global DB file.
    - This manager provides **thread-local** connections to that DB (DuckDB connections are not thread-safe).
    - Writes are serialized with an in-process writer lock.

    Thread Safety:
    - Each thread gets its own connection via thread-local storage
    - Write operations are protected by _writer_lock to ensure single writer
    """

    _instance = None
    _lock = threading.Lock()
    _writer_lock = threading.Lock()
    _thread_local = threading.local()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def _open_connection(self) -> duckdb.DuckDBPyConnection:
        """Open a new connection to the orchestration DB for the current thread."""
        from ghsci.settings.core_config import get_db_url

        db_url = get_db_url()
        conn = duckdb.connect(database=db_url, read_only=False)
        # Orchestration DB does not require spatial extension.
        configure_duckdb_connection(conn, spatial=False, enable_geoarrow=False)
        return conn

    def get_connection(self) -> duckdb.DuckDBPyConnection:
        """Return a thread-local connection to the orchestration DB."""
        conn = getattr(self._thread_local, "conn", None)
        if conn is None:
            with self._lock:
                # Double-check in case of races within a thread (rare but safe)
                conn = getattr(self._thread_local, "conn", None)
                if conn is None:
                    conn = self._open_connection()
                    self._thread_local.conn = conn
        return conn

    def close(self):
        """Close the current thread's connection (best-effort)."""
        conn = getattr(self._thread_local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._thread_local.conn = None

    @property
    def is_initialized(self) -> bool:
        """Check if this thread has an active connection."""
        return getattr(self._thread_local, "conn", None) is not None


# Create a singleton instance for the application
db_manager = DatabaseManager()


def execute_read(
    sql: str,
    parameters: Optional[Union[tuple, dict]] = None,
) -> Any:
    """Execute a read query and return a pandas DataFrame."""
    conn = db_manager.get_connection()
    return conn.execute(sql, parameters).fetchdf()


def execute_sql(
    sql: str,
    parameters: Optional[Union[tuple, dict]] = None,
) -> duckdb.DuckDBPyConnection:
    """Execute SQL and return the DuckDB cursor/connection (cursor-like)."""
    conn = db_manager.get_connection()
    return conn.execute(sql, parameters)


def execute_write(
    sql: str,
    parameters: Optional[Union[tuple, dict]] = None,
    transaction: bool = True,
) -> None:
    """
    Execute a write query, protected by an in-process lock.

    Args:
        sql: SQL statement to execute
        parameters: Optional parameters for the SQL statement
        transaction: If True (default), wrap the operation in an explicit transaction
                    for atomicity. DuckDB auto-commits by default, but explicit
                    transactions ensure proper rollback on errors.
    """
    acquired = db_manager._writer_lock.acquire(timeout=WRITER_ACQUIRE_TIMEOUT)
    if not acquired:
        raise RuntimeError(
            f"Database is busy (writer lock not acquired after {WRITER_ACQUIRE_TIMEOUT:.1f}s)"
        )
    try:
        conn = db_manager.get_connection()
        if transaction:
            conn.execute("BEGIN TRANSACTION")
        try:
            conn.execute(sql, parameters)
            if transaction:
                conn.execute("COMMIT")
        except Exception:
            if transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        db_manager._writer_lock.release()


def execute_write_multi(
    sql_statements: List[Tuple[str, Optional[Union[tuple, dict]]]],
    transaction: bool = True,
) -> None:
    """
    Execute multiple write statements in a single transaction.

    Args:
        sql_statements: List of (sql, parameters) tuples to execute
        transaction: If True (default), wrap all operations in one transaction.
                    If False, each statement is executed separately.

    Example:
        execute_write_multi([
            ("DELETE FROM job_logs WHERE job_id = ?", (job_id,)),
            ("DELETE FROM jobs WHERE id = ?", (job_id,)),
        ])
    """
    if not sql_statements:
        return

    acquired = db_manager._writer_lock.acquire(timeout=WRITER_ACQUIRE_TIMEOUT)
    if not acquired:
        raise RuntimeError(
            f"Database is busy (writer lock not acquired after {WRITER_ACQUIRE_TIMEOUT:.1f}s)"
        )
    try:
        conn = db_manager.get_connection()
        if transaction:
            conn.execute("BEGIN TRANSACTION")
        try:
            for sql, parameters in sql_statements:
                conn.execute(sql, parameters)
            if transaction:
                conn.execute("COMMIT")
        except Exception:
            if transaction:
                conn.execute("ROLLBACK")
            raise
    finally:
        db_manager._writer_lock.release()
