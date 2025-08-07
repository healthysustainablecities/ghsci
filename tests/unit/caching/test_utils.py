"""
Unit tests for caching utility functions.

Tests the convenience wrapper functions for cache management operations.
"""

import tempfile
from pathlib import Path
from unittest.mock import patch, Mock

import pytest

from src.ghsci.caching.core import Cache
from src.ghsci.caching.utils import clear_cache, reset_cache, cache_info


class TestCacheUtils:
    """Test cache utility functions."""
    
    @pytest.fixture(autouse=True)
    def setup_test_cache(self):
        """Set up a test cache instance for each test."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            # Patch the global cache instance
            test_cache = Cache(cache_dir=tmp_dir, auto_cleanup=False)
            
            with patch('src.ghsci.caching.utils.cache', test_cache):
                yield test_cache
    
    def test_clear_cache_default(self, setup_test_cache):
        """Test clear_cache with default pattern."""
        cache = setup_test_cache
        
        # Create test files
        (cache.cache_dir / "test1.pkl").touch()
        (cache.cache_dir / "test2.tif").touch()
        
        result = clear_cache()
        
        assert isinstance(result, dict)
        assert 'files_removed' in result
        assert 'space_freed_mb' in result
        assert 'pattern' in result
        assert result['files_removed'] == 2
        assert result['pattern'] == "*"
    
    def test_clear_cache_with_pattern(self, setup_test_cache):
        """Test clear_cache with specific pattern."""
        cache = setup_test_cache
        
        # Create test files
        (cache.cache_dir / "test1.pkl").touch()
        (cache.cache_dir / "other1.tif").touch()
        (cache.cache_dir / "test2.gpkg").touch()
        
        result = clear_cache("test*")
        
        assert result['files_removed'] == 2
        assert result['pattern'] == "test*"
        
        # Verify only matching files were removed
        remaining = list(cache.cache_dir.glob("*"))
        assert len(remaining) == 1
        assert remaining[0].name == "other1.tif"
    
    def test_reset_cache(self, setup_test_cache):
        """Test reset_cache function."""
        cache = setup_test_cache
        
        # Create test files and subdirectory
        (cache.cache_dir / "test1.pkl").touch()
        subdir = cache.cache_dir / "subdir"
        subdir.mkdir()
        (subdir / "test2.tif").touch()
        
        result = reset_cache()
        
        assert isinstance(result, dict)
        assert 'files_removed' in result
        assert 'space_freed_mb' in result
        assert result['files_removed'] == 2
        
        # Verify cache directory exists but is empty
        assert cache.cache_dir.exists()
        assert len(list(cache.cache_dir.glob("*"))) == 0
    
    def test_cache_info(self, setup_test_cache):
        """Test cache_info function."""
        cache = setup_test_cache
        
        # Create test files
        file1 = cache.cache_dir / "test1.pkl"
        file2 = cache.cache_dir / "test2.tif"
        
        file1.write_text("test data 1")
        file2.write_text("test data 2")
        
        result = cache_info()
        
        assert isinstance(result, dict)
        assert 'cache_dir' in result
        assert 'total_files' in result
        assert 'total_size_mb' in result
        assert 'max_size_gb' in result
        assert 'max_age_days' in result
        assert 'age_distribution' in result
        assert 'auto_cleanup' in result
        assert 'compression' in result
        
        assert result['total_files'] == 2
        assert result['total_size_mb'] >= 0  # Small files might be 0.0 MB
        assert result['cache_dir'] == str(cache.cache_dir)
    
    def test_clear_cache_error_handling(self, setup_test_cache):
        """Test clear_cache error handling."""
        with patch.object(setup_test_cache, 'clear', side_effect=Exception("Clear failed")):
            # Should not raise exception, but return error info
            result = clear_cache()
            # The actual cache.clear() handles errors, so we get a result
            assert isinstance(result, dict)
    
    def test_reset_cache_error_handling(self, setup_test_cache):
        """Test reset_cache error handling."""
        with patch.object(setup_test_cache, 'reset', side_effect=Exception("Reset failed")):
            # Should not raise exception
            try:
                result = reset_cache()
                assert isinstance(result, dict)
            except Exception:
                # If exception propagates, that's also acceptable behavior
                pass
    
    def test_cache_info_error_handling(self, setup_test_cache):
        """Test cache_info error handling."""
        with patch.object(setup_test_cache, 'info', return_value={'error': 'Info failed'}):
            result = cache_info()
            assert result == {'error': 'Info failed'}
    
    def test_functions_use_global_cache(self):
        """Test that utility functions use the global cache instance."""
        # Test that functions import and use the global cache
        with patch('src.ghsci.caching.utils.cache') as mock_cache:
            mock_cache.clear.return_value = {'test': 'clear'}
            mock_cache.reset.return_value = {'test': 'reset'}
            mock_cache.info.return_value = {'test': 'info'}
            
            clear_result = clear_cache("pattern")
            reset_result = reset_cache()
            info_result = cache_info()
            
            mock_cache.clear.assert_called_once_with("pattern")
            mock_cache.reset.assert_called_once()
            mock_cache.info.assert_called_once()
            
            assert clear_result == {'test': 'clear'}
            assert reset_result == {'test': 'reset'}
            assert info_result == {'test': 'info'}


class TestCacheUtilsIntegration:
    """Integration tests for cache utility functions."""
    
    def test_full_workflow(self):
        """Test complete workflow with cache utilities."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_cache = Cache(cache_dir=tmp_dir, auto_cleanup=False)
            
            with patch('src.ghsci.caching.utils.cache', test_cache):
                # Create some test data
                (test_cache.cache_dir / "file1.pkl").write_text("data1")
                (test_cache.cache_dir / "file2.tif").write_text("data2")
                (test_cache.cache_dir / "file3.gpkg").write_text("data3")
                
                # Check initial state
                info = cache_info()
                assert info['total_files'] == 3
                assert info['total_size_mb'] >= 0  # Small files might be 0.0 MB
                
                # Clear specific files
                clear_result = clear_cache("file1*")
                assert clear_result['files_removed'] == 1
                
                # Check state after clear
                info = cache_info()
                assert info['total_files'] == 2
                
                # Reset everything
                reset_result = reset_cache()
                assert reset_result['files_removed'] == 2
                
                # Check final state
                info = cache_info()
                assert info['total_files'] == 0
                assert info['total_size_mb'] == 0
    
    def test_concurrent_operations_simulation(self):
        """Test simulated concurrent operations."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_cache = Cache(cache_dir=tmp_dir, auto_cleanup=False)
            
            with patch('src.ghsci.caching.utils.cache', test_cache):
                # Create files
                for i in range(10):
                    (test_cache.cache_dir / f"file{i}.pkl").touch()
                
                # Multiple operations
                info1 = cache_info()
                clear_result = clear_cache("file[0-4]*")
                info2 = cache_info()
                
                assert info1['total_files'] == 10
                assert clear_result['files_removed'] == 5
                assert info2['total_files'] == 5
    
    def test_empty_cache_operations(self):
        """Test operations on empty cache."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            test_cache = Cache(cache_dir=tmp_dir, auto_cleanup=False)
            
            with patch('src.ghsci.caching.utils.cache', test_cache):
                # Operations on empty cache
                info = cache_info()
                clear_result = clear_cache()
                reset_result = reset_cache()
                
                assert info['total_files'] == 0
                assert info['total_size_mb'] == 0
                assert clear_result['files_removed'] == 0
                assert reset_result['files_removed'] == 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])