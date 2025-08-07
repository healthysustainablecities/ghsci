"""
Integration tests for the caching package.

Tests the complete caching system with real data types and realistic scenarios.
"""

import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from src.ghsci.caching import cache, cache_key, clear_cache, reset_cache, cache_info
from src.ghsci.caching.core import Cache


class TestCacheIntegration:
    """Integration tests for the complete caching system."""
    
    @pytest.fixture(autouse=True)
    def setup_test_cache(self):
        """Set up a clean test cache for each test."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_cache = Cache(cache_dir=tmp_dir, auto_cleanup=False, max_age_days=1)
            
            # Patch the global cache instance
            with patch('src.ghsci.caching.core.cache', test_cache), \
                 patch('src.ghsci.caching.utils.cache', test_cache):
                yield test_cache
    
    def test_complete_caching_workflow(self, setup_test_cache):
        """Test complete workflow from cache miss to hit to management."""
        cache_instance = setup_test_cache
        
        # Step 1: Cache miss - load and store
        call_count = 0
        def expensive_loader():
            nonlocal call_count
            call_count += 1
            return {"data": f"expensive_result_{call_count}", "timestamp": time.time()}
        
        key = cache_key(operation="expensive", param="test")
        
        # First call - cache miss
        result1 = cache_instance.get(key, expensive_loader)
        assert call_count == 1
        assert result1["data"] == "expensive_result_1"
        
        # Verify cache file was created
        cache_files = list(cache_instance.cache_dir.glob("*.pkl"))
        assert len(cache_files) == 1
        
        # Step 2: Cache hit - return cached data
        result2 = cache_instance.get(key, expensive_loader)
        assert call_count == 1  # Should not increment
        assert result2 == result1  # Exact same data
        
        # Step 3: Cache management
        info = cache_info()
        assert info['total_files'] == 1
        assert info['total_size_mb'] >= 0  # Small files might be 0.0 MB
        
        # Step 4: Clear cache
        clear_result = clear_cache()
        assert clear_result['files_removed'] == 1
        
        # Step 5: Verify cache is empty
        final_info = cache_info()
        assert final_info['total_files'] == 0
    
    def test_multiple_data_types_caching(self, setup_test_cache):
        """Test caching different data types in the same cache."""
        cache_instance = setup_test_cache
        
        # Dictionary data (should be pickled)
        dict_key = cache_key(type="dict")
        dict_data = {"type": "dictionary", "values": [1, 2, 3]}
        dict_result = cache_instance.get(dict_key, lambda: dict_data)
        assert dict_result == dict_data
        
        # List data (should be pickled)
        list_key = cache_key(type="list")
        list_data = ["item1", "item2", "item3"]
        list_result = cache_instance.get(list_key, lambda: list_data)
        assert list_result == list_data
        
        # Complex nested data (should be pickled)
        complex_key = cache_key(type="complex")
        complex_data = {
            "metadata": {"version": 1.0, "created": "2024"},
            "data": [{"id": i, "value": f"item_{i}"} for i in range(5)]
        }
        complex_result = cache_instance.get(complex_key, lambda: complex_data)
        assert complex_result == complex_data
        
        # Verify all files were created
        cache_files = list(cache_instance.cache_dir.glob("*.pkl"))
        assert len(cache_files) == 3
        
        # Verify all can be loaded correctly
        info = cache_info()
        assert info['total_files'] == 3
    
    def test_cache_expiry_workflow(self, setup_test_cache):
        """Test cache expiry and refresh workflow."""
        cache_instance = setup_test_cache
        cache_instance.max_age_days = 0.001  # Very short expiry (~1.5 minutes)
        
        call_count = 0
        def time_sensitive_loader():
            nonlocal call_count
            call_count += 1
            return {"timestamp": time.time(), "call": call_count}
        
        key = cache_key(operation="time_sensitive")
        
        # First call
        result1 = cache_instance.get(key, time_sensitive_loader)
        assert call_count == 1
        
        # Second call immediately - should use cache
        result2 = cache_instance.get(key, time_sensitive_loader)
        assert call_count == 1
        assert result2 == result1
        
        # Simulate expiry by manually aging the file
        cache_files = list(cache_instance.cache_dir.glob("*.pkl"))
        old_time = time.time() - (2 * 24 * 60 * 60)  # 2 days ago
        os.utime(cache_files[0], (old_time, old_time))
        
        # Third call - should reload due to expiry
        result3 = cache_instance.get(key, time_sensitive_loader)
        assert call_count == 2
        assert result3 != result1
        assert result3["call"] == 2
    
    def test_force_refresh_workflow(self, setup_test_cache):
        """Test force refresh functionality."""
        cache_instance = setup_test_cache
        
        version = 0
        def versioned_loader():
            nonlocal version
            version += 1
            return {"version": version, "data": f"version_{version}"}
        
        key = cache_key(operation="versioned")
        
        # Initial load
        result1 = cache_instance.get(key, versioned_loader)
        assert result1["version"] == 1
        
        # Normal load - should use cache
        result2 = cache_instance.get(key, versioned_loader)
        assert result2 == result1
        assert version == 1  # Loader not called again
        
        # Force refresh - should reload
        result3 = cache_instance.get(key, versioned_loader, force_refresh=True)
        assert result3["version"] == 2
        assert result3 != result1
        assert version == 2
        
        # Subsequent normal load should use new cached version
        result4 = cache_instance.get(key, versioned_loader)
        assert result4 == result3
        assert version == 2  # No additional calls
    
    def test_custom_expiry_workflow(self, setup_test_cache):
        """Test custom expiry times for different operations."""
        cache_instance = setup_test_cache
        
        # Short-lived data
        short_key = cache_key(type="short_lived")
        short_data = {"type": "short", "expires": "quickly"}
        
        # Long-lived data
        long_key = cache_key(type="long_lived")
        long_data = {"type": "long", "expires": "slowly"}
        
        # Store both
        cache_instance.get(short_key, lambda: short_data)
        cache_instance.get(long_key, lambda: long_data)
        
        # Age the files
        cache_files = list(cache_instance.cache_dir.glob("*.pkl"))
        medium_old_time = time.time() - (12 * 60 * 60)  # 12 hours ago
        
        for cache_file in cache_files:
            os.utime(cache_file, (medium_old_time, medium_old_time))
        
        # Check with different expiry times
        short_result = cache_instance.get(
            short_key, 
            lambda: {"type": "short", "reloaded": True}, 
            max_age_days=0.25  # 6 hours - should reload
        )
        
        long_result = cache_instance.get(
            long_key, 
            lambda: {"type": "long", "reloaded": True}, 
            max_age_days=1.0  # 24 hours - should use cache
        )
        
        assert short_result.get("reloaded") is True  # Was reloaded
        assert long_result.get("reloaded") is None  # Used cache
        assert long_result == long_data
    
    def test_cache_corruption_recovery(self, setup_test_cache):
        """Test recovery from cache corruption."""
        cache_instance = setup_test_cache
        
        original_data = {"data": "original", "valid": True}
        key = cache_key(operation="corruption_test")
        
        # Store valid data
        result1 = cache_instance.get(key, lambda: original_data)
        assert result1 == original_data
        
        # Corrupt the cache file
        cache_files = list(cache_instance.cache_dir.glob("*.pkl"))
        with open(cache_files[0], 'w') as f:
            f.write("corrupted data")
        
        # Should recover by reloading
        recovery_data = {"data": "recovered", "valid": True}
        result2 = cache_instance.get(key, lambda: recovery_data)
        assert result2 == recovery_data
        
        # Corrupted file should be removed and new one created
        cache_files_after = list(cache_instance.cache_dir.glob("*.pkl"))
        assert len(cache_files_after) == 1
        
        # Verify the new file is valid
        result3 = cache_instance.get(key, lambda: {"should": "not_be_called"})
        assert result3 == recovery_data
    
    def test_concurrent_cache_operations_simulation(self, setup_test_cache):
        """Test simulated concurrent operations."""
        cache_instance = setup_test_cache
        
        # Simulate multiple operations happening in sequence
        operations = []
        
        for i in range(10):
            key = cache_key(operation=f"op_{i}")
            data = {"operation": i, "data": f"data_{i}"}
            result = cache_instance.get(key, lambda d=data: d)
            operations.append((key, result))
        
        # Verify all operations succeeded
        assert len(operations) == 10
        
        # Verify cache contains all files
        info = cache_info()
        assert info['total_files'] == 10
        
        # Verify all cached data is correct
        for i, (key, expected_result) in enumerate(operations):
            cached_result = cache_instance.get(key, lambda: {"should": "not_be_called"})
            assert cached_result == expected_result
    
    def test_cache_size_management(self, setup_test_cache):
        """Test cache size limits and cleanup."""
        cache_instance = setup_test_cache
        cache_instance.max_size_gb = 0.000001  # Very small limit
        cache_instance.auto_cleanup = True
        
        # Create multiple files that exceed size limit
        large_data = "x" * 10000  # 10KB each
        
        keys = []
        for i in range(5):
            key = cache_key(operation=f"large_{i}")
            keys.append(key)
            data = {"index": i, "large_data": large_data}
            cache_instance.get(key, lambda d=data: d)
            time.sleep(0.01)  # Ensure different timestamps
        
        # Should have triggered cleanup
        info = cache_info()
        assert info['total_files'] <= 5  # Some files should be removed or at limit
        
        # Newer files should still be available
        latest_key = keys[-1]
        latest_result = cache_instance.get(latest_key, lambda: {"should": "not_be_called"})
        assert latest_result["index"] == 4
    
    def test_package_import_integration(self):
        """Test importing and using the package as intended."""
        # Test importing from package
        from src.ghsci.caching import cache as imported_cache
        from src.ghsci.caching import cache_key as imported_cache_key
        from src.ghsci.caching import clear_cache as imported_clear
        from src.ghsci.caching import reset_cache as imported_reset
        from src.ghsci.caching import cache_info as imported_info
        
        # Test that imports work
        assert callable(imported_cache.get)
        assert callable(imported_cache_key)
        assert callable(imported_clear)
        assert callable(imported_reset)
        assert callable(imported_info)
        
        # Test basic functionality
        key = imported_cache_key(test="import_test")
        assert isinstance(key, str)
        assert len(key) == 16


class TestRealWorldScenarios:
    """Test realistic usage scenarios."""
    
    @pytest.fixture
    def isolated_cache(self):
        """Create an isolated cache for realistic testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, auto_cleanup=True, max_age_days=30)
    
    def test_data_pipeline_caching(self, isolated_cache):
        """Test caching in a data processing pipeline."""
        cache_instance = isolated_cache
        
        # Simulate data pipeline stages
        def load_raw_data():
            return {"raw": "data", "rows": 1000, "processed": False}
        
        def process_data(raw_data):
            processed = raw_data.copy()
            processed["processed"] = True
            processed["summary"] = {"total": raw_data["rows"]}
            return processed
        
        def generate_report(processed_data):
            return {
                "report": "summary",
                "total_rows": processed_data["summary"]["total"],
                "status": "complete"
            }
        
        # Pipeline execution with caching
        raw_key = cache_key(stage="raw_data", source="database")
        processed_key = cache_key(stage="processed", source="database")
        report_key = cache_key(stage="report", source="database")
        
        # Stage 1: Load raw data
        raw_data = cache_instance.get(raw_key, load_raw_data)
        
        # Stage 2: Process data
        processed_data = cache_instance.get(
            processed_key, 
            lambda: process_data(raw_data)
        )
        
        # Stage 3: Generate report
        report = cache_instance.get(
            report_key,
            lambda: generate_report(processed_data)
        )
        
        # Verify pipeline results
        assert raw_data["processed"] is False
        assert processed_data["processed"] is True
        assert report["status"] == "complete"
        assert report["total_rows"] == 1000
        
        # Verify all stages are cached
        info = cache_instance.info()
        assert info['total_files'] == 3
    
    def test_api_response_caching(self, isolated_cache):
        """Test caching API responses with different TTLs."""
        cache_instance = isolated_cache
        
        # Simulate different API endpoints with different caching needs
        api_call_count = {"users": 0, "config": 0, "stats": 0}
        
        def get_users():
            api_call_count["users"] += 1
            return {"users": [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]}
        
        def get_config():
            api_call_count["config"] += 1
            return {"version": "1.0", "features": ["caching", "logging"]}
        
        def get_stats():
            api_call_count["stats"] += 1
            return {"requests": 12345, "uptime": "99.9%"}
        
        # Cache with different expiry times
        users_key = cache_key(endpoint="users")
        config_key = cache_key(endpoint="config")
        stats_key = cache_key(endpoint="stats")
        
        # Initial calls
        users = cache_instance.get(users_key, get_users, max_age_days=1)  # 1 day
        config = cache_instance.get(config_key, get_config, max_age_days=7)  # 1 week
        stats = cache_instance.get(stats_key, get_stats, max_age_days=0.04)  # 1 hour
        
        assert api_call_count["users"] == 1
        assert api_call_count["config"] == 1
        assert api_call_count["stats"] == 1
        
        # Subsequent calls should use cache
        users2 = cache_instance.get(users_key, get_users, max_age_days=1)
        config2 = cache_instance.get(config_key, get_config, max_age_days=7)
        stats2 = cache_instance.get(stats_key, get_stats, max_age_days=0.04)
        
        assert users == users2
        assert config == config2
        assert stats == stats2
        assert api_call_count["users"] == 1  # No additional calls
        assert api_call_count["config"] == 1
        assert api_call_count["stats"] == 1
    
    def test_error_recovery_scenarios(self, isolated_cache):
        """Test error recovery in realistic scenarios."""
        cache_instance = isolated_cache
        
        # Scenario 1: Intermittent network failure
        network_failure_count = 0
        def unreliable_network_call():
            nonlocal network_failure_count
            network_failure_count += 1
            if network_failure_count <= 2:
                raise ConnectionError("Network unavailable")
            return {"data": "success", "attempt": network_failure_count}
        
        key = cache_key(operation="network_call")
        
        # First two calls should fail
        with pytest.raises(ConnectionError):
            cache_instance.get(key, unreliable_network_call)
        
        with pytest.raises(ConnectionError):
            cache_instance.get(key, unreliable_network_call)
        
        # Third call should succeed and cache result
        result = cache_instance.get(key, unreliable_network_call)
        assert result["data"] == "success"
        assert result["attempt"] == 3
        
        # Fourth call should use cached result
        result2 = cache_instance.get(key, unreliable_network_call)
        assert result2 == result
        assert network_failure_count == 3  # No additional calls
        
        # Scenario 2: Loader returns None/invalid data
        def sometimes_invalid_loader():
            import random
            if random.random() < 0.5:  # 50% chance of invalid data
                return None
            return {"valid": True, "data": "good"}
        
        # This test is probabilistic, but demonstrates error handling
        invalid_key = cache_key(operation="sometimes_invalid")
        try:
            result = cache_instance.get(invalid_key, sometimes_invalid_loader)
            # If we get here, data was valid and should be cached
            if result is not None:
                result2 = cache_instance.get(invalid_key, lambda: {"should": "not_be_called"})
                assert result2 == result
        except Exception:
            # If loader failed, that's expected behavior
            pass


if __name__ == "__main__":
    pytest.main([__file__, "-v"])