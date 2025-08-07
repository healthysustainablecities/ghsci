"""
Unit tests for the core caching functionality.

Tests the main Cache class and cache_key function with comprehensive coverage
of all methods, edge cases, and error conditions.
"""

import json
import os
import pickle
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock, patch, MagicMock

import pytest

from src.ghsci.caching.core import Cache, cache_key


class TestCacheKey:
    """Test cache key generation."""
    
    def test_cache_key_basic(self):
        """Test basic cache key generation."""
        key = cache_key(param1="value", param2=42)
        assert isinstance(key, str)
        assert len(key) == 16  # MD5 hash truncated to 16 chars
    
    def test_cache_key_consistency(self):
        """Test cache key consistency with same parameters."""
        key1 = cache_key(param1="value", param2=42)
        key2 = cache_key(param1="value", param2=42)
        assert key1 == key2
    
    def test_cache_key_order_independence(self):
        """Test cache key is independent of parameter order."""
        key1 = cache_key(param1="value", param2=42)
        key2 = cache_key(param2=42, param1="value")
        assert key1 == key2
    
    def test_cache_key_different_values(self):
        """Test cache key differs with different values."""
        key1 = cache_key(param1="value1", param2=42)
        key2 = cache_key(param1="value2", param2=42)
        assert key1 != key2
    
    def test_cache_key_none_values_filtered(self):
        """Test None values are filtered out."""
        key1 = cache_key(param1="value", param2=None)
        key2 = cache_key(param1="value")
        assert key1 == key2
    
    def test_cache_key_complex_types(self):
        """Test cache key with complex data types."""
        key = cache_key(
            list_param=[1, 2, 3],
            dict_param={"a": 1, "b": 2},
            tuple_param=(1, 2, 3)
        )
        assert isinstance(key, str)
        assert len(key) == 16
    
    def test_cache_key_empty_params(self):
        """Test cache key with no parameters."""
        key = cache_key()
        assert isinstance(key, str)
        assert len(key) == 16


class TestCacheInitialization:
    """Test Cache class initialization."""
    
    def test_cache_init_defaults(self):
        """Test cache initialization with default values."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache = Cache(cache_dir=tmp_dir)
            assert cache.cache_dir == Path(tmp_dir)
            assert cache.max_age_days == 30
            assert cache.max_size_gb == 5.0
            assert cache.auto_cleanup is True
            assert cache.compression is True
    
    def test_cache_init_custom_values(self):
        """Test cache initialization with custom values."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache = Cache(
                cache_dir=tmp_dir,
                max_age_days=7,
                max_size_gb=10.0,
                auto_cleanup=False,
                compression=False
            )
            assert cache.cache_dir == Path(tmp_dir)
            assert cache.max_age_days == 7
            assert cache.max_size_gb == 10.0
            assert cache.auto_cleanup is False
            assert cache.compression is False
    
    def test_cache_directory_creation(self):
        """Test cache directory is created if it doesn't exist."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_dir = Path(tmp_dir) / "new_cache"
            assert not cache_dir.exists()
            
            cache = Cache(cache_dir=str(cache_dir), auto_cleanup=False)
            assert cache_dir.exists()
            assert cache_dir.is_dir()


class TestCacheBasicOperations:
    """Test basic cache operations."""
    
    @pytest.fixture
    def cache(self):
        """Create a cache instance for testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, auto_cleanup=False)
    
    def test_cache_miss_and_store(self, cache):
        """Test cache miss triggers loader and stores result."""
        def loader():
            return {"data": "test_value", "number": 42}
        
        key = "test_key"
        result = cache.get(key, loader)
        
        assert result == {"data": "test_value", "number": 42}
        
        # Check that file was created
        cache_files = list(cache.cache_dir.glob("test_key.*"))
        assert len(cache_files) == 1
        assert cache_files[0].suffix == ".pkl"  # Should be pickle for dict
    
    def test_cache_hit(self, cache):
        """Test cache hit returns stored data without calling loader."""
        def loader():
            return {"data": "original"}
        
        key = "test_key"
        
        # First call - cache miss
        result1 = cache.get(key, loader)
        assert result1 == {"data": "original"}
        
        # Second call - cache hit (loader should not be called)
        loader_mock = Mock(return_value={"data": "should_not_be_called"})
        result2 = cache.get(key, loader_mock)
        
        assert result2 == {"data": "original"}
        loader_mock.assert_not_called()
    
    def test_force_refresh(self, cache):
        """Test force_refresh bypasses cache."""
        def loader():
            return {"timestamp": time.time()}
        
        key = "test_key"
        
        # First call
        result1 = cache.get(key, loader)
        time.sleep(0.01)  # Ensure different timestamp
        
        # Second call with force_refresh
        result2 = cache.get(key, loader, force_refresh=True)
        
        assert result1["timestamp"] != result2["timestamp"]
    
    def test_custom_max_age(self, cache):
        """Test custom max_age_days parameter."""
        def loader():
            return {"data": "test"}
        
        key = "test_key"
        
        # Store data
        cache.get(key, loader)
        
        # Mock file modification time to be old
        cache_file = list(cache.cache_dir.glob("test_key.*"))[0]
        old_time = time.time() - (2 * 24 * 60 * 60)  # 2 days ago
        os.utime(cache_file, (old_time, old_time))
        
        # Should be cache miss with max_age_days=1
        loader_mock = Mock(return_value={"data": "fresh"})
        result = cache.get(key, loader_mock, max_age_days=1)
        
        assert result == {"data": "fresh"}
        loader_mock.assert_called_once()
    
    def test_corrupted_cache_handling(self, cache):
        """Test handling of corrupted cache files."""
        key = "test_key"
        
        # Create a corrupted cache file
        cache_file = cache.cache_dir / f"{key}.pkl"
        with open(cache_file, 'wb') as f:
            f.write(b"corrupted data")
        
        # Should fallback to loader
        loader_mock = Mock(return_value={"data": "fresh"})
        result = cache.get(key, loader_mock)
        
        assert result == {"data": "fresh"}
        loader_mock.assert_called_once()
        
        # Corrupted file should be replaced with fresh data
        # (the old corrupted file is removed and a new valid one is created)
        assert cache_file.exists()  # New file should exist
        
        # Verify the new file contains fresh data by loading it again
        result2 = cache.get(key, lambda: {"should": "not_be_called"})
        assert result2 == {"data": "fresh"}  # Should get cached data, not call loader


class TestCacheDataTypes:
    """Test caching different data types."""
    
    @pytest.fixture
    def cache(self):
        """Create a cache instance for testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, auto_cleanup=False)
    
    def test_cache_pickle_data(self, cache):
        """Test caching regular Python objects (pickle)."""
        def loader():
            return {"type": "dict", "data": [1, 2, 3]}
        
        key = "pickle_test"
        result = cache.get(key, loader)
        
        assert result == {"type": "dict", "data": [1, 2, 3]}
        
        cache_file = list(cache.cache_dir.glob("pickle_test.*"))[0]
        assert cache_file.suffix == ".pkl"
    
    def test_cache_xarray_data(self, cache):
        """Test caching xarray DataArray (GeoTIFF)."""
        # Mock xarray DataArray with rio extension
        mock_data = Mock()
        mock_data.rio = Mock()
        mock_data.values = Mock()  # Has values attribute
        
        # Mock the to_raster method to create a file
        def mock_to_raster(path, **kwargs):
            Path(path).touch()
        mock_data.rio.to_raster.side_effect = mock_to_raster
        
        def loader():
            return mock_data
        
        key = "xarray_test"
        result = cache.get(key, loader)
        
        assert result == mock_data
        mock_data.rio.to_raster.assert_called_once()
        
        # Check GeoTIFF file was created
        cache_files = list(cache.cache_dir.glob("xarray_test.*"))
        assert len(cache_files) == 1
        assert cache_files[0].suffix == ".tif"
    
    def test_cache_geopandas_data(self, cache):
        """Test caching GeoPandas GeoDataFrame (GeoPackage)."""
        # Mock GeoDataFrame - be specific about attributes to avoid xarray detection
        mock_gdf = Mock(spec=['to_file', 'geometry'])  # Only these attributes
        mock_gdf.geometry = Mock()  # Has geometry attribute
        
        # Mock the to_file method to create a file
        def mock_to_file(path, **kwargs):
            Path(path).touch()
        mock_gdf.to_file.side_effect = mock_to_file
        
        def loader():
            return mock_gdf
        
        key = "geopandas_test"
        result = cache.get(key, loader)
        
        assert result == mock_gdf
        mock_gdf.to_file.assert_called_once()
        
        # Check GeoPackage file was created
        cache_files = list(cache.cache_dir.glob("geopandas_test.*"))
        assert len(cache_files) == 1
        assert cache_files[0].suffix == ".gpkg"
    
    def test_cache_networkx_data(self, cache):
        """Test caching NetworkX Graph (GraphML)."""
        # Mock NetworkX Graph - be specific about attributes
        mock_graph = Mock(spec=['nodes', 'edges'])  # Only these attributes
        mock_graph.nodes = Mock()
        mock_graph.edges = Mock()
        
        # Mock the osmnx import and save_graphml function
        with patch('osmnx.save_graphml') as mock_save_graphml:
            # Mock save_graphml to create a file
            def mock_save_graphml_func(graph, path):
                Path(path).touch()
            mock_save_graphml.side_effect = mock_save_graphml_func
            
            def loader():
                return mock_graph
            
            key = "networkx_test"
            result = cache.get(key, loader)
            
            assert result == mock_graph
            mock_save_graphml.assert_called_once()
            
            # Check GraphML file was created
            cache_files = list(cache.cache_dir.glob("networkx_test.*"))
            assert len(cache_files) == 1
            assert cache_files[0].suffix == ".graphml"
    
    def test_save_fallback_to_pickle(self, cache):
        """Test fallback to pickle when specific format fails."""
        # Mock xarray DataArray that fails to save as GeoTIFF
        mock_data = Mock()
        mock_data.rio = Mock()
        mock_data.values = Mock()
        mock_data.rio.to_raster = Mock(side_effect=Exception("Save failed"))
        
        def loader():
            return mock_data
        
        key = "fallback_test"
        result = cache.get(key, loader)
        
        assert result == mock_data
        
        # Should fallback to pickle
        cache_files = list(cache.cache_dir.glob("fallback_test.*"))
        assert len(cache_files) == 1
        assert cache_files[0].suffix == ".pkl"


class TestCacheLoading:
    """Test cache loading functionality."""
    
    @pytest.fixture
    def cache(self):
        """Create a cache instance for testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, auto_cleanup=False)
    
    def test_load_pickle_file(self, cache):
        """Test loading pickle files."""
        test_data = {"test": "data", "number": 42}
        cache_file = cache.cache_dir / "test.pkl"
        
        # Create pickle file
        import gzip
        with gzip.open(cache_file, 'wb') as f:
            pickle.dump(test_data, f)
        
        result = cache._load(cache_file)
        assert result == test_data
    
    def test_load_geotiff_file(self, cache):
        """Test loading GeoTIFF files."""
        cache_file = cache.cache_dir / "test.tif"
        cache_file.touch()  # Create empty file
        
        mock_data = Mock()
        
        # Mock the rioxarray import and functions
        with patch('rioxarray.open_rasterio') as mock_open_rasterio:
            mock_open_rasterio.return_value.squeeze.return_value = mock_data
            
            result = cache._load(cache_file)
            
            assert result == mock_data
            mock_open_rasterio.assert_called_once_with(str(cache_file))
    
    def test_load_geopackage_file(self, cache):
        """Test loading GeoPackage files."""
        cache_file = cache.cache_dir / "test.gpkg"
        cache_file.touch()
        
        mock_gdf = Mock()
        
        # Mock the geopandas import and functions
        with patch('geopandas.read_file') as mock_read_file:
            mock_read_file.return_value = mock_gdf
            
            result = cache._load(cache_file)
            
            assert result == mock_gdf
            mock_read_file.assert_called_once_with(str(cache_file))
    
    def test_load_graphml_file(self, cache):
        """Test loading GraphML files."""
        cache_file = cache.cache_dir / "test.graphml"
        cache_file.touch()
        
        mock_graph = Mock()
        
        # Mock the osmnx import and functions
        with patch('osmnx.load_graphml') as mock_load_graphml:
            mock_load_graphml.return_value = mock_graph
            
            result = cache._load(cache_file)
            
            assert result == mock_graph
            mock_load_graphml.assert_called_once_with(str(cache_file))
    
    def test_load_unsupported_format(self, cache):
        """Test loading unsupported file format raises error."""
        cache_file = cache.cache_dir / "test.unknown"
        cache_file.touch()
        
        with pytest.raises(ValueError, match="Unsupported cache file format"):
            cache._load(cache_file)
    
    def test_load_file_error_handling(self, cache):
        """Test error handling during file loading."""
        cache_file = cache.cache_dir / "test.pkl"
        
        # Create invalid pickle file
        with open(cache_file, 'w') as f:
            f.write("invalid pickle data")
        
        with pytest.raises(ValueError, match="Failed to load pickle"):
            cache._load(cache_file)


class TestCacheManagement:
    """Test cache management operations."""
    
    @pytest.fixture
    def cache(self):
        """Create a cache instance for testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, auto_cleanup=False)
    
    def test_clear_all_files(self, cache):
        """Test clearing all cache files."""
        # Create test files
        (cache.cache_dir / "test1.pkl").touch()
        (cache.cache_dir / "test2.tif").touch()
        (cache.cache_dir / "test3.gpkg").touch()
        
        result = cache.clear()
        
        assert result['files_removed'] == 3
        assert result['pattern'] == "*"
        assert len(list(cache.cache_dir.glob("*"))) == 0
    
    def test_clear_pattern_matching(self, cache):
        """Test clearing files with pattern matching."""
        # Create test files
        (cache.cache_dir / "test1.pkl").touch()
        (cache.cache_dir / "other1.tif").touch()
        (cache.cache_dir / "test2.gpkg").touch()
        
        result = cache.clear("test*")
        
        assert result['files_removed'] == 2
        assert result['pattern'] == "test*"
        
        # Only 'other1.tif' should remain
        remaining = list(cache.cache_dir.glob("*"))
        assert len(remaining) == 1
        assert remaining[0].name == "other1.tif"
    
    def test_reset_cache(self, cache):
        """Test resetting entire cache directory."""
        # Create test files and subdirectories
        (cache.cache_dir / "test1.pkl").touch()
        subdir = cache.cache_dir / "subdir"
        subdir.mkdir()
        (subdir / "test2.tif").touch()
        
        result = cache.reset()
        
        assert result['files_removed'] == 2
        assert cache.cache_dir.exists()  # Directory should be recreated
        assert len(list(cache.cache_dir.glob("*"))) == 0
    
    def test_cache_info(self, cache):
        """Test cache info generation."""
        # Create test files with different ages
        file1 = cache.cache_dir / "test1.pkl"
        file2 = cache.cache_dir / "test2.tif"
        
        file1.write_text("test data 1")
        file2.write_text("test data 2")
        
        # Make file1 older
        old_time = time.time() - (2 * 24 * 60 * 60)  # 2 days ago
        os.utime(file1, (old_time, old_time))
        
        info = cache.info()
        
        assert info['total_files'] == 2
        assert info['total_size_mb'] >= 0  # Small files might be 0.0 MB
        assert info['max_age_days'] == cache.max_age_days
        assert info['auto_cleanup'] == cache.auto_cleanup
        assert 'age_distribution' in info
    
    def test_info_error_handling(self, cache):
        """Test cache info error handling."""
        # Mock the pathlib.Path.glob method to raise an exception
        with patch('pathlib.Path.glob', side_effect=Exception("Filesystem error")):
            info = cache.info()
            assert 'error' in info
            assert info['total_files'] == 0
            assert info['total_size_mb'] == 0.0
            assert 'cache_dir' in info


class TestCacheCleanup:
    """Test automatic cache cleanup functionality."""
    
    @pytest.fixture
    def cache(self):
        """Create a cache instance for testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, max_age_days=1, auto_cleanup=False)
    
    def test_cleanup_expired_files(self, cache):
        """Test cleanup removes expired files."""
        # Create files with different ages
        fresh_file = cache.cache_dir / "fresh.pkl"
        old_file = cache.cache_dir / "old.pkl"
        
        fresh_file.touch()
        old_file.touch()
        
        # Make old_file expired
        old_time = time.time() - (2 * 24 * 60 * 60)  # 2 days ago
        os.utime(old_file, (old_time, old_time))
        
        cache._cleanup_if_needed()
        
        assert fresh_file.exists()
        assert not old_file.exists()
    
    def test_cleanup_size_limit(self, cache):
        """Test cleanup removes files when size limit exceeded."""
        cache.max_size_gb = 0.000001  # 1KB limit - very small to force cleanup
        
        # Create files that definitely exceed the limit
        file1 = cache.cache_dir / "file1.pkl"
        file2 = cache.cache_dir / "file2.pkl"
        
        file1.write_text("a" * 2000)  # 2KB - exceeds limit alone
        time.sleep(0.01)
        file2.write_text("b" * 2000)  # 2KB - total 4KB >> 1KB limit
        
        cache._cleanup_if_needed()
        
        # Should remove files until under 80% of limit
        # Since 80% of 1KB = 0.8KB, and each file is 2KB, 
        # it should remove both files or at least the oldest
        files_remaining = sum(1 for f in [file1, file2] if f.exists())
        assert files_remaining <= 1  # At most one file should remain
    
    def test_cleanup_no_files(self, cache):
        """Test cleanup handles empty cache directory."""
        # Should not raise any errors
        cache._cleanup_if_needed()
        assert cache.cache_dir.exists()
    
    def test_cleanup_error_handling(self, cache):
        """Test cleanup error handling."""
        # Create a file and make it unremovable (simulate permission error)
        test_file = cache.cache_dir / "test.pkl"
        test_file.touch()
        
        # Mock unlink to raise exception
        original_unlink = Path.unlink
        def mock_unlink(self, missing_ok=False):
            if self.name == "test.pkl":
                raise PermissionError("Cannot remove file")
            return original_unlink(self, missing_ok=missing_ok)
        
        with patch.object(Path, 'unlink', mock_unlink):
            # Should not raise exception
            cache._cleanup_if_needed()
        
        # File should still exist
        assert test_file.exists()


class TestCacheValidation:
    """Test cache validation functionality."""
    
    @pytest.fixture
    def cache(self):
        """Create a cache instance for testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, max_age_days=1, auto_cleanup=False)
    
    def test_is_valid_file_exists_fresh(self, cache):
        """Test validation of fresh existing file."""
        base_path = cache.cache_dir / "test"
        cache_file = cache.cache_dir / "test.pkl"
        cache_file.touch()
        
        result = cache._is_valid(base_path)
        assert result == cache_file
    
    def test_is_valid_file_not_exists(self, cache):
        """Test validation when file doesn't exist."""
        base_path = cache.cache_dir / "nonexistent"
        
        result = cache._is_valid(base_path)
        assert result is None
    
    def test_is_valid_file_expired(self, cache):
        """Test validation of expired file."""
        base_path = cache.cache_dir / "test"
        cache_file = cache.cache_dir / "test.pkl"
        cache_file.touch()
        
        # Make file old
        old_time = time.time() - (2 * 24 * 60 * 60)  # 2 days ago
        os.utime(cache_file, (old_time, old_time))
        
        result = cache._is_valid(base_path)
        assert result is None
    
    def test_is_valid_no_expiry(self, cache):
        """Test validation with no expiry (max_age_days = 0)."""
        cache.max_age_days = 0
        
        base_path = cache.cache_dir / "test"
        cache_file = cache.cache_dir / "test.pkl"
        cache_file.touch()
        
        # Make file very old
        old_time = time.time() - (365 * 24 * 60 * 60)  # 1 year ago
        os.utime(cache_file, (old_time, old_time))
        
        result = cache._is_valid(base_path)
        assert result == cache_file  # Should still be valid
    
    def test_is_valid_custom_max_age(self, cache):
        """Test validation with custom max_age_days."""
        base_path = cache.cache_dir / "test"
        cache_file = cache.cache_dir / "test.pkl"
        cache_file.touch()
        
        # Make file 12 hours old
        old_time = time.time() - (12 * 60 * 60)
        os.utime(cache_file, (old_time, old_time))
        
        # Should be valid with 1 day limit
        result = cache._is_valid(base_path, max_age_days=1)
        assert result == cache_file
        
        # Should be invalid with 0.25 day (6 hour) limit
        result = cache._is_valid(base_path, max_age_days=0.25)
        assert result is None
    
    def test_is_valid_multiple_extensions(self, cache):
        """Test validation finds file with any supported extension."""
        base_path = cache.cache_dir / "test"
        
        # Create file with .tif extension
        cache_file = cache.cache_dir / "test.tif"
        cache_file.touch()
        
        result = cache._is_valid(base_path)
        assert result == cache_file
        
        # Create file with .pkl extension (should find first valid one)
        pkl_file = cache.cache_dir / "test.pkl"
        pkl_file.touch()
        
        result = cache._is_valid(base_path)
        assert result in [cache_file, pkl_file]  # Should find one of them


class TestCacheEdgeCases:
    """Test edge cases and error conditions."""
    
    @pytest.fixture
    def cache(self):
        """Create a cache instance for testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, auto_cleanup=False)
    
    def test_loader_exception(self, cache):
        """Test handling of exceptions in loader function."""
        def failing_loader():
            raise ValueError("Loader failed")
        
        with pytest.raises(ValueError, match="Loader failed"):
            cache.get("test_key", failing_loader)
    
    def test_save_exception_handling(self, cache):
        """Test handling of save exceptions."""
        def loader():
            return {"data": "test"}
        
        # Mock _save to raise exception
        with patch.object(cache, '_save', side_effect=Exception("Save failed")):
            # Should not raise exception (error handling)
            result = cache.get("test_key", loader)
            assert result == {"data": "test"}
    
    def test_concurrent_access_simulation(self, cache):
        """Test simulation of concurrent access."""
        call_count = 0
        
        def loader():
            nonlocal call_count
            call_count += 1
            return {"call": call_count}
        
        key = "concurrent_test"
        
        # Multiple rapid calls
        results = []
        for _ in range(5):
            results.append(cache.get(key, loader))
        
        # All results should be the same (cached)
        assert all(r == results[0] for r in results)
        assert call_count == 1  # Loader should only be called once
    
    def test_very_long_key(self, cache):
        """Test handling of very long cache keys."""
        long_key = "x" * 1000
        
        def loader():
            return {"data": "test"}
        
        result = cache.get(long_key, loader)
        assert result == {"data": "test"}
        
        # File should be created (key gets hashed)
        cache_files = list(cache.cache_dir.glob("*.pkl"))
        assert len(cache_files) == 1
    
    def test_special_characters_in_key(self, cache):
        """Test handling of special characters in cache keys."""
        special_key = "test/key\\with:special<chars>|*?"
        
        def loader():
            return {"data": "special"}
        
        result = cache.get(special_key, loader)
        assert result == {"data": "special"}
    
    def test_empty_cache_directory_permissions(self):
        """Test handling of cache directory permission issues."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_dir = Path(tmp_dir) / "restricted"
            cache_dir.mkdir(mode=0o444)  # Read-only
            
            try:
                # This might raise an exception depending on the system
                cache = Cache(cache_dir=str(cache_dir), auto_cleanup=False)
                
                def loader():
                    return {"data": "test"}
                
                # Should handle permission errors gracefully
                result = cache.get("test_key", loader)
                assert result == {"data": "test"}
                
            except (PermissionError, OSError):
                # Expected on some systems
                pass
            finally:
                # Restore permissions for cleanup
                cache_dir.chmod(0o755)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])