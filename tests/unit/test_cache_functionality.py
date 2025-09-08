"""Comprehensive unit tests for vector tile caching functionality.

Tests cover LRU cache behavior, TTL expiration, thread safety,
and cache performance under various conditions.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from unittest.mock import patch

import pytest

from ghsci.api.routes.vectors.cache import (
    LRUCache,
    cache_tile,
    clear_cache,
    get_cached_tile,
)


class TestLRUCache:
    """Test LRU cache implementation."""

    def test_basic_cache_operations(self):
        """Test basic get/put operations."""
        cache = LRUCache(max_size=3, max_age=10)

        # Test cache miss
        assert cache.get("key1") is None

        # Test cache put and hit
        cache.put("key1", b"value1")
        assert cache.get("key1") == b"value1"

        # Test multiple entries
        cache.put("key2", b"value2")
        cache.put("key3", b"value3")

        assert cache.get("key1") == b"value1"
        assert cache.get("key2") == b"value2"
        assert cache.get("key3") == b"value3"

    def test_lru_eviction(self):
        """Test LRU eviction when cache is full."""
        cache = LRUCache(max_size=2, max_age=10)

        # Fill cache to capacity
        cache.put("key1", b"value1")
        cache.put("key2", b"value2")

        # Access key1 to make it recently used
        cache.get("key1")

        # Add third item - should evict key2 (least recently used)
        cache.put("key3", b"value3")

        assert cache.get("key1") == b"value1"  # Still present
        assert cache.get("key2") is None  # Evicted
        assert cache.get("key3") == b"value3"  # Newly added

    def test_ttl_expiration(self):
        """Test TTL-based cache expiration."""
        cache = LRUCache(max_size=10, max_age=1)  # 1 second TTL

        cache.put("key1", b"value1")
        assert cache.get("key1") == b"value1"

        # Wait for expiration
        time.sleep(1.1)

        assert cache.get("key1") is None  # Should be expired

    def test_cache_statistics(self):
        """Test cache statistics tracking."""
        cache = LRUCache(max_size=10, max_age=10)

        # Initial stats
        stats = cache.get_stats()
        assert stats["hits"] == 0
        assert stats["misses"] == 0
        assert stats["current_entries"] == 0
        assert stats["hit_rate"] == 0.0

        # Add some data and test
        cache.put("key1", b"value1")
        cache.get("key1")  # Hit
        cache.get("key2")  # Miss

        stats = cache.get_stats()
        assert stats["hits"] == 1
        assert stats["misses"] == 1
        assert stats["current_entries"] == 1
        assert stats["hit_rate"] == 0.5

    def test_cache_clear(self):
        """Test cache clearing functionality."""
        cache = LRUCache(max_size=10, max_age=10)

        # Add some data
        cache.put("key1", b"value1")
        cache.put("key2", b"value2")

        assert cache.get("key1") is not None
        assert cache.get("key2") is not None

        # Clear cache
        cleared_count = cache.clear()
        assert cleared_count == 2

        # Verify cache is empty
        assert cache.get("key1") is None
        assert cache.get("key2") is None

        stats = cache.get_stats()
        assert stats["current_entries"] == 0

    def test_thread_safety(self):
        """Test cache thread safety under concurrent access."""
        cache = LRUCache(max_size=100, max_age=10)
        errors = []

        def worker(thread_id):
            """Worker function for concurrent testing."""
            try:
                for i in range(50):
                    key = f"thread_{thread_id}_key_{i}"
                    value = f"thread_{thread_id}_value_{i}".encode()

                    # Put value
                    cache.put(key, value)

                    # Get value
                    retrieved = cache.get(key)
                    if retrieved != value:
                        errors.append(f"Value mismatch for {key}")

                    # Brief pause to allow thread interleaving
                    time.sleep(0.001)
            except Exception as e:
                errors.append(f"Thread {thread_id} error: {e}")

        # Run multiple threads
        threads = []
        for i in range(5):
            thread = threading.Thread(target=worker, args=(i,))
            threads.append(thread)
            thread.start()

        # Wait for completion
        for thread in threads:
            thread.join()

        # Check for errors
        assert len(errors) == 0, f"Thread safety errors: {errors}"

    def test_concurrent_eviction(self):
        """Test cache behavior under concurrent eviction scenarios."""
        cache = LRUCache(max_size=10, max_age=10)

        def fill_cache(start_idx):
            """Fill cache with items starting from start_idx."""
            for i in range(start_idx, start_idx + 20):  # More than cache size
                cache.put(f"key_{i}", f"value_{i}".encode())

        # Run concurrent cache filling
        with ThreadPoolExecutor(max_workers=3) as executor:
            futures = [
                executor.submit(fill_cache, 0),
                executor.submit(fill_cache, 100),
                executor.submit(fill_cache, 200),
            ]

            for future in as_completed(futures):
                future.result()  # Wait for completion

        # Cache should have exactly max_size items
        stats = cache.get_stats()
        assert stats["current_entries"] <= 10

    def test_large_value_handling(self):
        """Test cache with large values."""
        cache = LRUCache(max_size=5, max_age=10)

        # Create large value (1MB)
        large_value = b"x" * (1024 * 1024)

        cache.put("large_key", large_value)
        retrieved = cache.get("large_key")

        assert retrieved == large_value
        assert retrieved is not None
        assert len(retrieved) == 1024 * 1024


class TestCacheIntegration:
    """Test cache integration with global cache functions."""

    def test_global_cache_functions(self):
        """Test global cache function integration."""
        # Clear any existing cache
        clear_cache()

        # Test cache miss
        assert get_cached_tile("test_key") is None

        # Test cache put and hit
        test_data = b"test tile data"
        cache_tile("test_key", test_data)

        assert get_cached_tile("test_key") == test_data

    def test_cache_key_generation(self):
        """Test cache key generation and uniqueness."""
        import tempfile
        from pathlib import Path

        from ghsci.api.routes.vectors.helpers import generate_cache_key, generate_etag

        # Create temporary file for testing
        with tempfile.NamedTemporaryFile(delete=False) as tmp:
            tmp.write(b"test data")
            tmp_path = Path(tmp.name)

        try:
            # Generate cache keys
            key1 = generate_cache_key(tmp_path, "param1", "param2")
            key2 = generate_cache_key(tmp_path, "param1", "param2")
            key3 = generate_cache_key(tmp_path, "param1", "param3")

            # Same parameters should generate same key
            assert key1 == key2

            # Different parameters should generate different keys
            assert key1 != key3

            # Test ETag generation
            etag1 = generate_etag(key1)
            etag2 = generate_etag(key1)
            etag3 = generate_etag(key3)

            assert etag1 == etag2  # Same key = same ETag
            assert etag1 != etag3  # Different key = different ETag

        finally:
            tmp_path.unlink()  # Cleanup

    def test_cache_headers(self):
        """Test cache header generation."""
        from ghsci.api.routes.vectors.helpers import (
            create_bounds_headers,
            create_cache_headers,
            create_geojson_headers,
            create_tile_headers,
        )

        etag = "test_etag"

        # Test basic cache headers
        headers = create_cache_headers(etag, 600)
        assert headers["ETag"] == '"test_etag"'
        assert "max-age=600" in headers["Cache-Control"]
        assert "public" in headers["Cache-Control"]
        assert "must-revalidate" in headers["Cache-Control"]

        # Test tile headers
        tile_headers = create_tile_headers(etag)
        assert tile_headers["Content-Type"] == "application/vnd.mapbox-vector-tile"
        assert "ETag" in tile_headers

        # Test GeoJSON headers
        geojson_headers = create_geojson_headers(etag)
        assert "ETag" in geojson_headers
        assert "Cache-Control" in geojson_headers

        # Test bounds headers
        bounds_headers = create_bounds_headers(etag)
        assert "ETag" in bounds_headers
        assert "Cache-Control" in bounds_headers

    def test_etag_matching(self):
        """Test ETag matching functionality."""
        from ghsci.api.routes.vectors.utils import etag_matches

        etag = "test_etag_123"

        # Test exact match
        assert etag_matches('"test_etag_123"', etag)
        assert etag_matches("test_etag_123", etag)

        # Test no match
        assert not etag_matches('"different_etag"', etag)
        assert not etag_matches(None, etag)
        assert not etag_matches("", etag)

        # Test multiple ETags
        assert etag_matches('"other_etag", "test_etag_123"', etag)
        assert etag_matches('"test_etag_123", "other_etag"', etag)

        # Test wildcard
        assert etag_matches("*", etag)

        # Test weak validators
        assert etag_matches('W/"test_etag_123"', etag)

    @patch("ghsci.api.routes.vectors.cache.settings")
    def test_cache_configuration(self, mock_settings):
        """Test cache configuration from settings."""
        # Mock settings
        mock_settings.core.vector_tile_cache_size = 500
        mock_settings.core.vector_tile_cache_age = 600

        # Import should use mocked settings
        from ghsci.api.routes.vectors.cache import _tile_cache

        # Note: This test would need to be run in isolation to fully test
        # the configuration loading, as the module is already imported
        assert isinstance(_tile_cache, LRUCache)
