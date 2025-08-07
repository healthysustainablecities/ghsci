"""
Comprehensive unit tests for connection_manager.py

Tests all functionalities including:
- Connection configuration and validation
- Connection pool management
- Error handling and edge cases
- Context managers and decorators
- Extension loading
- Resource cleanup
"""

import pytest
import tempfile
import os
import shutil
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock
import duckdb
import logging

from ghsci.spatial.storage.connection_manager import (
    ConnectionConfig,
    ConnectionPool,
    ConfigurationError,
    configure_connection,
    get_connection,
    close_connection,
    close_all_connections,
    execute,
    execute_write,
    execute_read,
    connection_context,
    with_connection,
    DEFAULT_MAX_MEMORY,
    DEFAULT_THREADS,
    DEFAULT_AUTO_LOAD_SPATIAL,
    DEFAULT_AUTO_LOAD_GEOARROW,
    DEFAULT_CONNECTION_TIMEOUT
)


class TestConnectionConfig:
    """Test ConnectionConfig dataclass with validation."""
    
    def test_default_configuration(self):
        """Test default configuration values."""
        config = ConnectionConfig()
        assert config.db_url == ":memory:"
        assert config.max_memory == DEFAULT_MAX_MEMORY
        assert config.threads == DEFAULT_THREADS
        assert config.auto_load_spatial == DEFAULT_AUTO_LOAD_SPATIAL
        assert config.auto_load_geoarrow == DEFAULT_AUTO_LOAD_GEOARROW
        assert config.connection_timeout == DEFAULT_CONNECTION_TIMEOUT
    
    def test_custom_configuration(self):
        """Test custom configuration values."""
        config = ConnectionConfig(
            db_url="test.db",
            max_memory="4GB",
            threads=2,
            auto_load_spatial=False,
            auto_load_geoarrow=False,
            connection_timeout=60
        )
        assert config.db_url == "test.db"
        assert config.max_memory == "4GB"
        assert config.threads == 2
        assert config.auto_load_spatial is False
        assert config.auto_load_geoarrow is False
        assert config.connection_timeout == 60
    
    def test_invalid_threads(self):
        """Test validation of invalid threads parameter."""
        with pytest.raises(ConfigurationError, match="'threads' must be a positive integer"):
            ConnectionConfig(threads=0)
        
        with pytest.raises(ConfigurationError, match="'threads' must be a positive integer"):
            ConnectionConfig(threads=-1)
        
        with pytest.raises(ConfigurationError, match="'threads' must be a positive integer"):
            ConnectionConfig(threads="invalid")
    
    def test_invalid_max_memory(self):
        """Test validation of invalid max_memory parameter."""
        with pytest.raises(ConfigurationError, match="'max_memory' must be a string"):
            ConnectionConfig(max_memory=123)
        
        with pytest.raises(ConfigurationError, match="'max_memory' must be a string"):
            ConnectionConfig(max_memory=None)
    
    def test_invalid_connection_timeout(self):
        """Test validation of invalid connection_timeout parameter."""
        with pytest.raises(ConfigurationError, match="'connection_timeout' must be a positive number"):
            ConnectionConfig(connection_timeout=0)
        
        with pytest.raises(ConfigurationError, match="'connection_timeout' must be a positive number"):
            ConnectionConfig(connection_timeout=-1)
        
        with pytest.raises(ConfigurationError, match="'connection_timeout' must be a positive number"):
            ConnectionConfig(connection_timeout="invalid")
    
    def test_ensure_db_directory_memory_db(self):
        """Test that memory database doesn't create directories."""
        config = ConnectionConfig(db_url=":memory:")
        # Should not raise any exceptions
        assert config.db_url == ":memory:"
    
    def test_ensure_db_directory_file_db(self):
        """Test directory creation for file-based databases."""
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "subdir" / "test.db"
            config = ConnectionConfig(db_url=str(db_path))
            
            # Directory should be created
            assert db_path.parent.exists()
            assert config.db_url == str(db_path)
    
    def test_ensure_db_directory_directory_db(self):
        """Test directory creation for directory-based databases."""
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "subdir" / "db_directory"
            config = ConnectionConfig(db_url=str(db_path))
            
            # Directory should be created
            assert db_path.exists()
            assert config.db_url == str(db_path)
    
    def test_ensure_db_directory_permission_error(self):
        """Test handling of permission errors during directory creation."""
        with patch('pathlib.Path.mkdir') as mock_mkdir:
            mock_mkdir.side_effect = PermissionError("Permission denied")
            
            # Should not raise exception, just log warning
            config = ConnectionConfig(db_url="/root/test.db")
            assert config.db_url == "/root/test.db"


class TestConnectionPool:
    """Test ConnectionPool class."""
    
    def setup_method(self):
        """Set up test environment."""
        self.pool = ConnectionPool()
    
    def teardown_method(self):
        """Clean up test environment."""
        self.pool.close_all()
    
    def test_initial_state(self):
        """Test initial state of connection pool."""
        assert self.pool._connections == {}
        assert self.pool._configs == {}
    
    def test_configure_connection(self):
        """Test connection configuration."""
        self.pool.configure("test", db_url=":memory:", threads=2)
        
        assert "test" in self.pool._configs
        config = self.pool._configs["test"]
        assert config.db_url == ":memory:"
        assert config.threads == 2
    
    def test_configure_multiple_connections(self):
        """Test configuring multiple connections."""
        self.pool.configure("conn1", db_url=":memory:", threads=1)
        self.pool.configure("conn2", db_url=":memory:", threads=2)
        
        assert len(self.pool._configs) == 2
        assert self.pool._configs["conn1"].threads == 1
        assert self.pool._configs["conn2"].threads == 2
    
    def test_get_connection_without_config(self):
        """Test getting connection without prior configuration."""
        with pytest.raises(ConfigurationError, match="No connection configuration for 'test'"):
            self.pool.get_connection("test")
    
    def test_get_connection_creates_connection(self):
        """Test that get_connection creates a new connection."""
        self.pool.configure("test", db_url=":memory:")
        conn = self.pool.get_connection("test")
        
        assert conn is not None
        assert "test" in self.pool._connections
        assert self.pool._connections["test"] is conn
    
    def test_get_connection_reuses_existing(self):
        """Test that get_connection reuses existing connections."""
        self.pool.configure("test", db_url=":memory:")
        conn1 = self.pool.get_connection("test")
        conn2 = self.pool.get_connection("test")
        
        assert conn1 is conn2
    
    def test_close_connection(self):
        """Test closing a specific connection."""
        self.pool.configure("test", db_url=":memory:")
        conn = self.pool.get_connection("test")
        
        self.pool.close("test")
        assert self.pool._connections["test"] is None
    
    def test_close_nonexistent_connection(self):
        """Test closing a connection that doesn't exist."""
        # Should not raise any exception
        self.pool.close("nonexistent")
    
    def test_close_all_connections(self):
        """Test closing all connections."""
        self.pool.configure("conn1", db_url=":memory:")
        self.pool.configure("conn2", db_url=":memory:")
        
        conn1 = self.pool.get_connection("conn1")
        conn2 = self.pool.get_connection("conn2")
        
        self.pool.close_all()
        
        assert self.pool._connections["conn1"] is None
        assert self.pool._connections["conn2"] is None
    
    def test_execute_sql(self):
        """Test executing SQL through the pool."""
        self.pool.configure("test", db_url=":memory:")
        result = self.pool.execute("SELECT 1 as test", name="test")
        
        assert result is not None
        # Verify the result
        df = result.fetchdf()
        assert df.iloc[0]["test"] == 1
    
    def test_execute_sql_with_parameters(self):
        """Test executing SQL with parameters."""
        self.pool.configure("test", db_url=":memory:")
        self.pool.execute("CREATE TABLE test (id INTEGER, name VARCHAR)", name="test")
        self.pool.execute("INSERT INTO test VALUES (?, ?)", (1, "test"), name="test")
        
        result = self.pool.execute("SELECT * FROM test WHERE id = ?", (1,), name="test")
        df = result.fetchdf()
        assert len(df) == 1
        assert df.iloc[0]["name"] == "test"
    
    def test_context_manager(self):
        """Test connection pool as context manager."""
        with self.pool as pool:
            pool.configure("test", db_url=":memory:")
            conn = pool.get_connection("test")
            assert conn is not None
        
        # Connections should be closed after context exit
        assert pool._connections["test"] is None
    
    @patch('duckdb.connect')
    def test_create_connection_with_spatial_extension(self, mock_connect):
        """Test connection creation with spatial extension."""
        mock_conn = Mock()
        mock_connect.return_value = mock_conn
        
        self.pool.configure("test", db_url=":memory:", auto_load_spatial=True)
        self.pool.get_connection("test")
        
        # Verify spatial extension was loaded
        mock_conn.execute.assert_any_call("INSTALL spatial")
        mock_conn.execute.assert_any_call("LOAD spatial")
    
    @patch('duckdb.connect')
    def test_create_connection_without_spatial_extension(self, mock_connect):
        """Test connection creation without spatial extension."""
        mock_conn = Mock()
        mock_connect.return_value = mock_conn
        
        self.pool.configure("test", db_url=":memory:", auto_load_spatial=False)
        self.pool.get_connection("test")
        
        # Verify spatial extension was not loaded (but other config calls are made)
        spatial_calls = [call for call in mock_conn.execute.call_args_list 
                        if 'spatial' in str(call)]
        assert len(spatial_calls) == 0, "Spatial extension should not be loaded"
    
    @patch('duckdb.connect')
    def test_create_connection_with_geoarrow_extension(self, mock_connect):
        """Test connection creation with GeoArrow extension."""
        mock_conn = Mock()
        mock_connect.return_value = mock_conn
        
        self.pool.configure("test", db_url=":memory:", auto_load_spatial=True, auto_load_geoarrow=True)
        self.pool.get_connection("test")
        
        # Verify GeoArrow extensions were registered
        mock_conn.execute.assert_any_call("CALL register_geoarrow_extensions()")
    
    @patch('duckdb.connect')
    def test_create_connection_duckdb_import_error(self, mock_connect):
        """Test handling of DuckDB import error."""
        mock_connect.side_effect = RuntimeError("duckdb not found")
        
        self.pool.configure("test", db_url=":memory:")
        
        with pytest.raises(RuntimeError, match="Failed to create connection.*duckdb not found"):
            self.pool.get_connection("test")
    
    @patch('duckdb.connect')
    def test_create_connection_general_error(self, mock_connect):
        """Test handling of general connection errors."""
        mock_connect.side_effect = Exception("Connection failed")
        
        self.pool.configure("test", db_url=":memory:")
        
        with pytest.raises(RuntimeError, match="Failed to create connection"):
            self.pool.get_connection("test")
    
    @patch('duckdb.connect')
    def test_spatial_extension_load_error(self, mock_connect):
        """Test handling of spatial extension load errors."""
        mock_conn = Mock()
        mock_conn.execute.side_effect = lambda sql: None if "INSTALL spatial" not in sql else Exception("Extension not found")
        mock_connect.return_value = mock_conn
        
        # Should not raise exception, just log warning
        self.pool.configure("test", db_url=":memory:", auto_load_spatial=True)
        conn = self.pool.get_connection("test")
        assert conn is not None


class TestModuleLevelFunctions:
    """Test module-level public API functions."""
    
    def setup_method(self):
        """Set up test environment."""
        close_all_connections()
    
    def teardown_method(self):
        """Clean up test environment."""
        close_all_connections()
    
    def test_configure_connection(self):
        """Test configure_connection function."""
        configure_connection("test", db_url=":memory:", threads=2)
        
        # Verify configuration was applied
        conn = get_connection("test")
        assert conn is not None
    
    def test_get_connection_default(self):
        """Test get_connection with default name."""
        configure_connection(db_url=":memory:")
        conn = get_connection()
        assert conn is not None
    
    def test_get_connection_named(self):
        """Test get_connection with named connection."""
        configure_connection("test", db_url=":memory:")
        conn = get_connection("test")
        assert conn is not None
    
    def test_close_connection(self):
        """Test close_connection function."""
        configure_connection("test", db_url=":memory:")
        conn = get_connection("test")
        
        close_connection("test")
        # Connection should be closed
        assert conn is not None  # The object exists but is closed
    
    def test_close_all_connections(self):
        """Test close_all_connections function."""
        configure_connection("conn1", db_url=":memory:")
        configure_connection("conn2", db_url=":memory:")
        
        get_connection("conn1")
        get_connection("conn2")
        
        close_all_connections()
        # All connections should be closed
    
    def test_execute_functions(self):
        """Test execute, execute_write, and execute_read functions."""
        configure_connection("test", db_url=":memory:")
        
        # Test execute
        result = execute("SELECT 1 as test", name="test")
        assert result is not None
        
        # Test execute_write
        result = execute_write("CREATE TABLE test (id INTEGER)", name="test")
        assert result is not None
        
        # Test execute_read
        result = execute_read("SELECT * FROM test", name="test")
        assert result is not None
    
    def test_execute_with_parameters(self):
        """Test execute with parameters."""
        configure_connection("test", db_url=":memory:")
        execute("CREATE TABLE test (id INTEGER, name VARCHAR)", name="test")
        execute("INSERT INTO test VALUES (?, ?)", (1, "test"), name="test")
        
        result = execute("SELECT * FROM test WHERE id = ?", (1,), name="test")
        df = result.fetchdf()
        assert len(df) == 1
        assert df.iloc[0]["name"] == "test"


class TestContextManagers:
    """Test context managers and decorators."""
    
    def setup_method(self):
        """Set up test environment."""
        close_all_connections()
    
    def teardown_method(self):
        """Clean up test environment."""
        close_all_connections()
    
    def test_connection_context(self):
        """Test connection_context context manager."""
        configure_connection("test", db_url=":memory:")
        
        with connection_context("test") as conn:
            assert conn is not None
            result = conn.execute("SELECT 1 as test")
            assert result is not None
    
    def test_connection_context_without_config(self):
        """Test connection_context with unconfigured connection."""
        with pytest.raises(ConfigurationError):
            with connection_context("nonexistent") as conn:
                pass
    
    def test_with_connection_decorator(self):
        """Test with_connection decorator."""
        configure_connection("test", db_url=":memory:")
        
        @with_connection
        def test_function(conn, value):
            result = conn.execute("SELECT ? as test", (value,))
            return result.fetchdf().iloc[0]["test"]
        
        result = test_function(42, name="test")
        assert result == 42
    
    def test_with_connection_decorator_default_name(self):
        """Test with_connection decorator with default connection name."""
        configure_connection(db_url=":memory:")
        
        @with_connection
        def test_function(conn, value):
            result = conn.execute("SELECT ? as test", (value,))
            return result.fetchdf().iloc[0]["test"]
        
        result = test_function(42)
        assert result == 42


class TestErrorHandling:
    """Test error handling and edge cases."""
    
    def setup_method(self):
        """Set up test environment."""
        close_all_connections()
    
    def teardown_method(self):
        """Clean up test environment."""
        close_all_connections()
    
    def test_invalid_sql_execution(self):
        """Test handling of invalid SQL."""
        configure_connection("test", db_url=":memory:")
        
        with pytest.raises(Exception):  # DuckDB will raise an exception for invalid SQL
            execute("INVALID SQL STATEMENT", name="test")
    
    def test_connection_timeout(self):
        """Test connection timeout handling."""
        # This is more of an integration test, but we can test the configuration
        configure_connection("test", db_url=":memory:", connection_timeout=5)
        
        conn = get_connection("test")
        assert conn is not None
    
    def test_memory_limit_configuration(self):
        """Test memory limit configuration."""
        configure_connection("test", db_url=":memory:", max_memory="1GB")
        
        conn = get_connection("test")
        assert conn is not None
    
    def test_threads_configuration(self):
        """Test threads configuration."""
        configure_connection("test", db_url=":memory:", threads=1)
        
        conn = get_connection("test")
        assert conn is not None
    
    def test_file_database_creation(self):
        """Test file-based database creation."""
        # Create a temporary directory and let DuckDB create the file
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "test.db")
            
            # Close any existing connections first
            close_all_connections()
            
            configure_connection("test", db_url=db_path)
            conn = get_connection("test")
            assert conn is not None
            
            # Test that we can write to the file
            execute("CREATE TABLE test (id INTEGER)", name="test")
            execute("INSERT INTO test VALUES (1)", name="test")
            
            result = execute("SELECT * FROM test", name="test")
            df = result.fetchdf()
            assert len(df) == 1
            assert df.iloc[0]["id"] == 1
            
            # Clean up
            close_all_connections()
    
    def test_concurrent_connections(self):
        """Test handling of concurrent connections."""
        configure_connection("conn1", db_url=":memory:")
        configure_connection("conn2", db_url=":memory:")
        
        conn1 = get_connection("conn1")
        conn2 = get_connection("conn2")
        
        assert conn1 is not conn2
        
        # Test that connections are independent
        execute("CREATE TABLE test1 (id INTEGER)", name="conn1")
        execute("CREATE TABLE test2 (id INTEGER)", name="conn2")
        
        # Should not interfere with each other
        result1 = execute("SELECT name FROM sqlite_master WHERE type='table'", name="conn1")
        result2 = execute("SELECT name FROM sqlite_master WHERE type='table'", name="conn2")
        
        tables1 = [row[0] for row in result1.fetchall()]
        tables2 = [row[0] for row in result2.fetchall()]
        
        assert "test1" in tables1
        assert "test2" in tables2
        assert "test1" not in tables2
        assert "test2" not in tables1


class TestIntegration:
    """Integration tests for real-world scenarios."""
    
    def setup_method(self):
        """Set up test environment."""
        close_all_connections()
    
    def teardown_method(self):
        """Clean up test environment."""
        close_all_connections()
    
    def test_complete_workflow(self):
        """Test complete workflow from configuration to cleanup."""
        # Configure connection
        configure_connection("workflow", db_url=":memory:", threads=2, max_memory="1GB")
        
        # Use connection
        with connection_context("workflow") as conn:
            # Create table
            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, name VARCHAR, email VARCHAR)")
            
            # Insert data
            conn.execute("INSERT INTO users VALUES (1, 'Alice', 'alice@example.com')")
            conn.execute("INSERT INTO users VALUES (2, 'Bob', 'bob@example.com')")
            
            # Query data
            result = conn.execute("SELECT * FROM users ORDER BY id")
            df = result.fetchdf()
            
            assert len(df) == 2
            assert df.iloc[0]["name"] == "Alice"
            assert df.iloc[1]["name"] == "Bob"
        
        # Clean up
        close_connection("workflow")
    
    def test_multiple_workflows(self):
        """Test multiple concurrent workflows."""
        # Configure multiple connections
        configure_connection("workflow1", db_url=":memory:")
        configure_connection("workflow2", db_url=":memory:")
        
        # Workflow 1
        with connection_context("workflow1") as conn1:
            conn1.execute("CREATE TABLE data1 (id INTEGER, value VARCHAR)")
            conn1.execute("INSERT INTO data1 VALUES (1, 'data1')")
        
        # Workflow 2
        with connection_context("workflow2") as conn2:
            conn2.execute("CREATE TABLE data2 (id INTEGER, value VARCHAR)")
            conn2.execute("INSERT INTO data2 VALUES (1, 'data2')")
        
        # Verify isolation
        result1 = execute("SELECT * FROM data1", name="workflow1")
        result2 = execute("SELECT * FROM data2", name="workflow2")
        
        df1 = result1.fetchdf()
        df2 = result2.fetchdf()
        
        assert len(df1) == 1
        assert len(df2) == 1
        assert df1.iloc[0]["value"] == "data1"
        assert df2.iloc[0]["value"] == "data2"
        
        # Clean up
        close_all_connections()
    
    def test_error_recovery(self):
        """Test error recovery and connection resilience."""
        configure_connection("recovery", db_url=":memory:")
        
        # First operation - should work
        with connection_context("recovery") as conn:
            conn.execute("CREATE TABLE test (id INTEGER)")
            conn.execute("INSERT INTO test VALUES (1)")
        
        # Simulate an error and recovery
        try:
            execute("INVALID SQL", name="recovery")
        except Exception:
            pass  # Expected error
        
        # Should still be able to use the connection
        with connection_context("recovery") as conn:
            result = conn.execute("SELECT * FROM test")
            df = result.fetchdf()
            assert len(df) == 1
            assert df.iloc[0]["id"] == 1
        
        close_connection("recovery")


class TestPerformance:
    """Performance and stress tests."""
    
    def setup_method(self):
        """Set up test environment."""
        close_all_connections()
    
    def teardown_method(self):
        """Clean up test environment."""
        close_all_connections()
    
    def test_connection_reuse_performance(self):
        """Test performance of connection reuse."""
        configure_connection("perf", db_url=":memory:")
        
        import time
        
        # Time multiple connection gets
        start_time = time.time()
        for _ in range(100):
            conn = get_connection("perf")
            assert conn is not None
        end_time = time.time()
        
        # Should be very fast due to connection reuse
        assert end_time - start_time < 1.0  # Should complete in under 1 second
    
    def test_concurrent_operations(self):
        """Test concurrent operations on different connections."""
        import threading
        import time
        
        configure_connection("concurrent1", db_url=":memory:")
        configure_connection("concurrent2", db_url=":memory:")
        
        results = []
        errors = []
        
        def worker(conn_name, worker_id):
            try:
                with connection_context(conn_name) as conn:
                    conn.execute(f"CREATE TABLE worker_{worker_id} (id INTEGER)")
                    for i in range(10):
                        conn.execute(f"INSERT INTO worker_{worker_id} VALUES (?)", (i,))
                    
                    result = conn.execute(f"SELECT COUNT(*) as count FROM worker_{worker_id}")
                    count = result.fetchone()[0]
                    results.append((worker_id, count))
            except Exception as e:
                errors.append((worker_id, str(e)))
        
        # Start multiple threads
        threads = []
        for i in range(5):
            conn_name = "concurrent1" if i % 2 == 0 else "concurrent2"
            thread = threading.Thread(target=worker, args=(conn_name, i))
            threads.append(thread)
            thread.start()
        
        # Wait for all threads to complete
        for thread in threads:
            thread.join()
        
        # Verify results
        assert len(errors) == 0, f"Errors occurred: {errors}"
        assert len(results) == 5
        
        for worker_id, count in results:
            assert count == 10, f"Worker {worker_id} expected 10, got {count}"
        
        close_all_connections()


if __name__ == "__main__":
    pytest.main([__file__, "-v"]) 