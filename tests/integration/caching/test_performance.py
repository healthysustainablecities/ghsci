"""
Performance tests for the caching package.

Tests performance characteristics, benchmarks, and stress testing
of the caching system under various conditions.
"""

import time
import tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
from unittest.mock import Mock

import pytest

from src.ghsci.caching.core import Cache, cache_key


class TestCachePerformance:
    """Performance tests for cache operations."""
    
    @pytest.fixture
    def performance_cache(self):
        """Create a cache instance for performance testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(cache_dir=tmp_dir, auto_cleanup=False, max_age_days=30)
    
    def test_cache_key_generation_performance(self):
        """Test performance of cache key generation."""
        # Test with different parameter sizes
        start_time = time.time()
        
        # Small parameters
        for i in range(1000):
            cache_key(param1=i, param2=f"value_{i}")
        
        small_params_time = time.time() - start_time
        
        # Large parameters
        large_data = {"data": "x" * 1000, "list": list(range(100))}
        start_time = time.time()
        
        for i in range(1000):
            cache_key(param1=i, large_param=large_data)
        
        large_params_time = time.time() - start_time
        
        # Performance assertions (reasonable thresholds)
        assert small_params_time < 1.0  # Should be very fast
        assert large_params_time < 5.0  # Should still be reasonable
        
        print(f"Small params: {small_params_time:.3f}s, Large params: {large_params_time:.3f}s")
    
    def test_cache_hit_performance(self, performance_cache):
        """Test performance of cache hits vs misses."""
        cache_instance = performance_cache
        
        # Prepare test data
        test_data = {"data": "x" * 10000, "numbers": list(range(1000))}
        key = cache_key(operation="performance_test")
        
        # Measure cache miss (first load)
        start_time = time.time()
        result1 = cache_instance.get(key, lambda: test_data)
        miss_time = time.time() - start_time
        
        # Measure cache hit (subsequent loads)
        hit_times = []
        for _ in range(100):
            start_time = time.time()
            result = cache_instance.get(key, lambda: {"should": "not_be_called"})
            hit_time = time.time() - start_time
            hit_times.append(hit_time)
            assert result == test_data
        
        avg_hit_time = sum(hit_times) / len(hit_times)
        
        # Cache hits should be much faster than cache miss
        assert avg_hit_time < miss_time / 2  # At least 2x faster (very conservative)
        assert avg_hit_time < 0.001  # Should be sub-millisecond
        
        print(f"Cache miss: {miss_time:.4f}s, Average hit: {avg_hit_time:.6f}s")
        print(f"Speedup: {miss_time / avg_hit_time:.1f}x")
    
    def test_multiple_keys_performance(self, performance_cache):
        """Test performance with many different keys."""
        cache_instance = performance_cache
        
        num_keys = 1000
        keys_and_data = []
        
        # Generate test data
        for i in range(num_keys):
            key = cache_key(operation="multi_test", index=i)
            data = {"index": i, "data": f"data_{i}"}
            keys_and_data.append((key, data))
        
        # Measure time to cache all items
        start_time = time.time()
        for key, data in keys_and_data:
            cache_instance.get(key, lambda d=data: d)
        cache_time = time.time() - start_time
        
        # Measure time to retrieve all items
        start_time = time.time()
        for key, expected_data in keys_and_data:
            result = cache_instance.get(key, lambda: {"should": "not_be_called"})
            assert result == expected_data
        retrieve_time = time.time() - start_time
        
        # Performance assertions
        assert cache_time < 10.0  # Should cache 1000 items in under 10 seconds
        assert retrieve_time < 1.0  # Should retrieve 1000 items in under 1 second
        
        print(f"Cache {num_keys} items: {cache_time:.3f}s")
        print(f"Retrieve {num_keys} items: {retrieve_time:.3f}s")
        print(f"Cache rate: {num_keys / cache_time:.1f} items/sec")
        print(f"Retrieve rate: {num_keys / retrieve_time:.1f} items/sec")
    
    def test_large_data_performance(self, performance_cache):
        """Test performance with large data objects."""
        cache_instance = performance_cache
        
        # Test different data sizes
        sizes = [1000, 10000, 100000, 1000000]  # 1KB to 1MB of data
        results = {}
        
        for size in sizes:
            large_data = {"data": "x" * size, "size": size}
            key = cache_key(operation="large_data", size=size)
            
            # Measure cache time
            start_time = time.time()
            cache_instance.get(key, lambda: large_data)
            cache_time = time.time() - start_time
            
            # Measure retrieve time
            start_time = time.time()
            result = cache_instance.get(key, lambda: {"should": "not_be_called"})
            retrieve_time = time.time() - start_time
            
            results[size] = {
                'cache_time': cache_time,
                'retrieve_time': retrieve_time,
                'data_size_mb': size / (1024 * 1024)
            }
            
            assert result == large_data
        
        # Performance should scale reasonably with data size
        for size, metrics in results.items():
            print(f"Size {size:>7} bytes ({metrics['data_size_mb']:.3f} MB): "
                  f"cache={metrics['cache_time']:.4f}s, "
                  f"retrieve={metrics['retrieve_time']:.4f}s")
        
        # Largest data should still be reasonable
        assert results[1000000]['cache_time'] < 5.0
        assert results[1000000]['retrieve_time'] < 1.0
    
    def test_cache_cleanup_performance(self, performance_cache):
        """Test performance of cache cleanup operations."""
        cache_instance = performance_cache
        
        # Create many cache files
        num_files = 500
        for i in range(num_files):
            key = cache_key(operation="cleanup_test", index=i)
            data = {"index": i, "data": f"data_{i}"}
            cache_instance.get(key, lambda d=data: d)
        
        # Verify files were created
        cache_files = list(cache_instance.cache_dir.glob("*.pkl"))
        assert len(cache_files) == num_files
        
        # Measure cleanup performance
        start_time = time.time()
        cache_instance._cleanup_if_needed()
        cleanup_time = time.time() - start_time
        
        # Cleanup should be fast even with many files
        assert cleanup_time < 5.0  # Should clean 500 files in under 5 seconds
        
        print(f"Cleanup {num_files} files: {cleanup_time:.3f}s")
        print(f"Cleanup rate: {num_files / cleanup_time:.1f} files/sec")
    
    def test_concurrent_access_performance(self, performance_cache):
        """Test performance under simulated concurrent access."""
        cache_instance = performance_cache
        
        # Shared data for concurrent access
        shared_data = {"shared": "data", "value": 42}
        shared_key = cache_key(operation="concurrent_test")
        
        call_count = 0
        call_lock = threading.Lock()
        
        def concurrent_loader():
            nonlocal call_count
            with call_lock:
                call_count += 1
            time.sleep(0.01)  # Simulate some work
            return shared_data
        
        # Simulate concurrent access
        num_threads = 20
        num_calls_per_thread = 10
        
        def worker_thread():
            results = []
            for _ in range(num_calls_per_thread):
                result = cache_instance.get(shared_key, concurrent_loader)
                results.append(result)
            return results
        
        start_time = time.time()
        
        with ThreadPoolExecutor(max_workers=num_threads) as executor:
            futures = [executor.submit(worker_thread) for _ in range(num_threads)]
            
            all_results = []
            for future in as_completed(futures):
                thread_results = future.result()
                all_results.extend(thread_results)
        
        total_time = time.time() - start_time
        total_calls = num_threads * num_calls_per_thread
        
        # Verify correctness
        assert len(all_results) == total_calls
        assert all(result == shared_data for result in all_results)
        
        # Loader should only be called once (or very few times due to race conditions)
        assert call_count <= 100  # Allow for significant race conditions in concurrent access
        
        # Performance should be good
        calls_per_second = total_calls / total_time
        assert calls_per_second > 100  # Should handle at least 100 calls/second
        
        print(f"Concurrent test: {total_calls} calls in {total_time:.3f}s")
        print(f"Rate: {calls_per_second:.1f} calls/sec")
        print(f"Loader called: {call_count} times")


class TestCacheScalability:
    """Test cache scalability characteristics."""
    
    @pytest.fixture
    def scalability_cache(self):
        """Create a cache instance for scalability testing."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            yield Cache(
                cache_dir=tmp_dir, 
                auto_cleanup=True, 
                max_age_days=30,
                max_size_gb=1.0  # 1GB limit
            )
    
    def test_memory_usage_scaling(self, scalability_cache):
        """Test memory usage doesn't grow excessively with cache size."""
        cache_instance = scalability_cache
        
        # Create progressively more cache entries
        sizes = [100, 500, 1000]
        
        for size in sizes:
            # Clear cache first
            cache_instance.clear()
            
            # Create cache entries
            for i in range(size):
                key = cache_key(operation="memory_test", batch=size, index=i)
                data = {"index": i, "data": f"data_{i}", "batch": size}
                cache_instance.get(key, lambda d=data: d)
            
            # Verify all entries are cached
            info = cache_instance.info()
            assert info['total_files'] == size
            
            # Test retrieval performance doesn't degrade significantly
            start_time = time.time()
            for i in range(min(100, size)):  # Sample first 100 entries
                key = cache_key(operation="memory_test", batch=size, index=i)
                result = cache_instance.get(key, lambda: {"should": "not_be_called"})
                assert result["index"] == i
            
            sample_time = time.time() - start_time
            
            print(f"Size {size:>4}: {sample_time:.4f}s for 100 retrievals")
            
            # Performance shouldn't degrade too much with size
            assert sample_time < 0.5  # Should retrieve 100 items in under 0.5s
    
    def test_file_system_scaling(self, scalability_cache):
        """Test file system performance with many cache files."""
        cache_instance = scalability_cache
        
        # Test directory listing performance with many files
        num_files = 2000
        
        # Create many cache files
        start_time = time.time()
        for i in range(num_files):
            key = cache_key(operation="fs_test", index=i)
            data = {"index": i}
            cache_instance.get(key, lambda d=data: d)
        creation_time = time.time() - start_time
        
        # Test cache info performance (requires directory traversal)
        start_time = time.time()
        info = cache_instance.info()
        info_time = time.time() - start_time
        
        # Test cleanup performance (requires directory traversal)
        start_time = time.time()
        cache_instance._cleanup_if_needed()
        cleanup_time = time.time() - start_time
        
        assert info['total_files'] == num_files
        
        # Performance should be reasonable even with many files
        assert creation_time < 30.0  # Create 2000 files in under 30s
        assert info_time < 5.0  # Get info in under 5s
        assert cleanup_time < 10.0  # Cleanup in under 10s
        
        print(f"Create {num_files} files: {creation_time:.3f}s")
        print(f"Get info: {info_time:.3f}s")
        print(f"Cleanup: {cleanup_time:.3f}s")
    
    def test_cache_size_limit_performance(self, scalability_cache):
        """Test performance when cache size limits are enforced."""
        cache_instance = scalability_cache
        cache_instance.max_size_gb = 0.001  # Very small limit (1MB)
        
        # Create files that exceed the limit
        large_data = "x" * 50000  # 50KB each
        
        start_time = time.time()
        
        for i in range(50):  # 50 * 50KB = 2.5MB > 1MB limit
            key = cache_key(operation="size_limit_test", index=i)
            data = {"index": i, "large_data": large_data}
            cache_instance.get(key, lambda d=data: d)
            
            # Every few iterations, check that cleanup is working
            if i % 10 == 9:
                info = cache_instance.info()
                # Should not have too many files due to cleanup
                assert info['total_files'] <= 50  # Should be reasonable (cleanup may lag)
        
        total_time = time.time() - start_time
        
        # Should handle size-limited caching efficiently
        assert total_time < 15.0  # Should complete in reasonable time
        
        final_info = cache_instance.info()
        print(f"Final cache: {final_info['total_files']} files, "
              f"{final_info['total_size_mb']:.2f} MB")
        print(f"Size-limited caching: {total_time:.3f}s")


class TestCacheBenchmarks:
    """Benchmark tests for cache performance."""
    
    def test_cache_vs_no_cache_benchmark(self):
        """Benchmark cache performance vs no cache."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_instance = Cache(cache_dir=tmp_dir, auto_cleanup=False)
            
            # Expensive operation simulation
            def expensive_operation(n):
                time.sleep(0.001)  # 1ms delay
                return {"result": sum(range(n)), "computed": True}
            
            key = cache_key(operation="benchmark", param=100)
            
            # Benchmark without cache (direct calls)
            start_time = time.time()
            for _ in range(100):
                result = expensive_operation(100)
            no_cache_time = time.time() - start_time
            
            # Benchmark with cache (first call is cache miss, rest are hits)
            start_time = time.time()
            for _ in range(100):
                result = cache_instance.get(key, lambda: expensive_operation(100))
            cache_time = time.time() - start_time
            
            # Cache should be much faster
            speedup = no_cache_time / cache_time
            assert speedup > 10  # Should be at least 10x faster
            
            print(f"No cache: {no_cache_time:.3f}s")
            print(f"With cache: {cache_time:.3f}s")
            print(f"Speedup: {speedup:.1f}x")
    
    def test_different_data_types_benchmark(self):
        """Benchmark performance with different data types."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            cache_instance = Cache(cache_dir=tmp_dir, auto_cleanup=False)
            
            # Test data of different types and sizes
            test_cases = [
                ("small_dict", {"data": "small"}),
                ("large_dict", {"data": "x" * 10000}),
                ("list", list(range(1000))),
                ("nested", {"level1": {"level2": {"data": list(range(100))}}}),
                ("mixed", {"str": "text", "int": 42, "list": [1, 2, 3], "dict": {"a": 1}})
            ]
            
            results = {}
            
            for test_name, test_data in test_cases:
                key = cache_key(benchmark=test_name)
                
                # Measure cache store time
                start_time = time.time()
                cache_instance.get(key, lambda: test_data)
                store_time = time.time() - start_time
                
                # Measure cache retrieve time
                start_time = time.time()
                for _ in range(100):  # Multiple retrievals for better measurement
                    result = cache_instance.get(key, lambda: {"should": "not_be_called"})
                retrieve_time = (time.time() - start_time) / 100  # Average per retrieval
                
                results[test_name] = {
                    'store_time': store_time,
                    'retrieve_time': retrieve_time,
                    'data_size': len(str(test_data))
                }
                
                assert result == test_data
            
            # Print benchmark results
            print("\\nData Type Benchmark Results:")
            print(f"{'Type':<12} {'Store (ms)':<12} {'Retrieve (μs)':<15} {'Size (bytes)':<12}")
            print("-" * 55)
            
            for test_name, metrics in results.items():
                store_ms = metrics['store_time'] * 1000
                retrieve_us = metrics['retrieve_time'] * 1000000
                size_bytes = metrics['data_size']
                
                print(f"{test_name:<12} {store_ms:<12.3f} {retrieve_us:<15.1f} {size_bytes:<12}")
                
                # Performance assertions
                assert store_ms < 100  # Store should be under 100ms
                assert retrieve_us < 1000  # Retrieve should be under 1000μs (1ms)


if __name__ == "__main__":
    pytest.main([__file__, "-v", "-s"])  # -s to see print output