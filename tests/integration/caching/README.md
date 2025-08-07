# Caching Package Integration Tests

Integration and performance tests for the GHSCI caching package, focusing on system behavior, workflows, and performance characteristics.

## Test Structure

```
tests/integration/caching/
├── __init__.py                    # Test package marker
├── conftest.py                    # Integration test fixtures and configuration
├── test_integration.py            # Integration workflow tests
├── test_performance.py            # Performance and scalability tests
└── README.md                      # This file
```

## Test Categories

### 1. Integration Tests (`test_integration.py`)
- **Complete Workflows**: End-to-end cache miss → hit → management cycles
- **Multiple Data Types**: Different data types in same cache system
- **Cache Expiry Workflows**: Time-based expiry and refresh patterns
- **Force Refresh Workflows**: Bypassing cache when needed
- **Custom Expiry Patterns**: Different TTLs for different operations
- **Corruption Recovery**: Handling and recovering from corrupted cache files
- **Concurrent Operations**: Simulated multi-threaded access patterns
- **Cache Size Management**: Size limits and automatic cleanup behavior
- **Package Import Integration**: Testing public API imports and usage
- **Real-World Scenarios**: Data pipelines, API caching, error recovery workflows

### 2. Performance Tests (`test_performance.py`)
- **Cache Key Performance**: Generation speed with different parameter sizes
- **Hit vs Miss Performance**: Speed comparisons and speedup measurements
- **Multiple Keys Performance**: Handling many different cache keys efficiently
- **Large Data Performance**: Performance with different data sizes (1KB to 1MB+)
- **Cleanup Performance**: Speed of cache maintenance operations
- **Concurrent Access Performance**: Performance under simulated concurrent load
- **Memory Usage Scaling**: Memory efficiency as cache size grows
- **File System Scaling**: Performance with many cache files (1000+)
- **Size Limit Performance**: Efficiency when size limits are enforced
- **Benchmarks**: Comprehensive cache vs no-cache performance comparisons

## Integration Test Focus

These tests focus on system behavior and interactions:
- **End-to-end workflows**: Complete user scenarios
- **Real data types**: Actual xarray, GeoPandas, NetworkX objects
- **System integration**: File system, memory, concurrent access
- **Performance validation**: Ensuring significant speedups (100x+)
- **Scalability testing**: Behavior with large datasets and many files
- **Error recovery**: Resilience to corruption, permission issues, etc.

## Performance Benchmarks

Expected performance characteristics validated by these tests:

- **Cache key generation**: < 1ms for typical parameters
- **Cache hits**: < 1ms (sub-millisecond for small data)
- **Cache vs no-cache speedup**: 100x+ faster for repeated operations
- **Cleanup operations**: < 5 seconds for 1000 files
- **Concurrent access**: > 100 operations/second
- **Large data handling**: Reasonable performance up to 1MB objects
- **Memory efficiency**: Linear scaling with cache size

## Running Integration Tests

### Prerequisites
```bash
# Install required packages
pip install pytest pytest-cov

# Ensure you're in the project root
cd /path/to/ghsci
```

### Quick Test Commands
```bash
# Run all integration tests
python3 -m pytest tests/integration/caching/ -v

# Run only integration tests (no performance)
python3 -m pytest tests/integration/caching/ -m "integration and not performance" -v

# Run only performance benchmarks
python3 -m pytest tests/integration/caching/ -m "performance" -v -s

# Run with coverage
python3 -m pytest tests/integration/caching/ --cov=src.ghsci.caching --cov-report=html -v
```

### Additional Test Options
```bash
# Run only integration tests (no performance)
python3 -m pytest tests/integration/caching/ -m "integration and not performance" -v

# Run specific test file
python3 -m pytest tests/integration/caching/test_integration.py -v

# Run tests matching pattern
python3 -m pytest tests/integration/caching/ -k "workflow" -v

# Run slow tests with output
python3 -m pytest tests/integration/caching/ -m "slow" -v -s
```

## Test Fixtures

### Integration Fixtures (from `conftest.py`)
- **`temp_cache_dir`**: Temporary cache directory for isolation
- **`integration_cache`**: Cache instance configured for integration testing
- **`performance_cache`**: Cache instance optimized for performance testing
- **`performance_data`**: Test data of various sizes for benchmarking
- **`mock_expensive_operation`**: Configurable expensive operation simulator

### Test Markers
- **`@pytest.mark.integration`**: All tests in this directory (automatic)
- **`@pytest.mark.performance`**: Performance benchmark tests
- **`@pytest.mark.slow`**: Tests that may take several seconds

## Key Integration Scenarios

### 1. Complete Caching Workflow
```python
def test_complete_workflow():
    # Cache miss → store → cache hit → management
    key = cache_key(operation="workflow_test")
    
    # First call - cache miss
    result1 = cache.get(key, expensive_loader)
    
    # Second call - cache hit
    result2 = cache.get(key, expensive_loader)
    assert result1 == result2
    
    # Cache management
    info = cache_info()
    clear_cache()
```

### 2. Performance Validation
```python
def test_performance_validation():
    # Measure cache miss vs hit performance
    miss_time = time_cache_miss()
    hit_time = time_cache_hit()
    
    speedup = miss_time / hit_time
    assert speedup > 100  # At least 100x faster
```

### 3. Real-World Data Pipeline
```python
def test_data_pipeline():
    # Simulate data processing pipeline with caching
    raw_data = cache.get("raw", load_raw_data)
    processed = cache.get("processed", lambda: process(raw_data))
    report = cache.get("report", lambda: generate_report(processed))
    
    # Verify pipeline efficiency
    assert all_stages_cached()
```

### 4. Concurrent Access Simulation
```python
def test_concurrent_access():
    # Simulate multiple threads accessing same cache
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(cache_operation) for _ in range(100)]
        results = [f.result() for f in futures]
    
    # Verify correctness and performance
    assert all_results_consistent(results)
```

## Performance Test Categories

### 1. Speed Tests
- Cache key generation performance
- Cache hit vs miss timing
- Large data handling speed

### 2. Scalability Tests
- Many cache keys performance
- Large cache directory handling
- Memory usage scaling

### 3. Stress Tests
- Concurrent access under load
- Size limit enforcement
- Cleanup operation efficiency

### 4. Benchmark Tests
- Cache vs no-cache comparisons
- Different data type performance
- System resource utilization

## Test Quality Metrics

- **Integration Coverage**: All major workflows tested
- **Performance Coverage**: All critical paths benchmarked
- **Scenario Coverage**: Real-world usage patterns validated
- **Stress Coverage**: System limits and edge cases tested
- **Reliability**: Tests are deterministic and repeatable

## Continuous Integration

These integration tests are designed for CI/CD environments:

- **Reasonable execution time**: Complete suite in < 5 minutes
- **Resource conscious**: Respects system limits and cleanup
- **Isolated**: Each test uses temporary directories
- **Comprehensive**: Covers all integration scenarios
- **Benchmarked**: Validates performance characteristics

## Contributing

When adding new integration scenarios:

1. **Add comprehensive workflow tests** for new features
2. **Include performance benchmarks** for performance-critical paths
3. **Test real-world scenarios** that users will encounter
4. **Validate error recovery** and edge cases
5. **Update documentation** in this README

The integration test suite ensures the caching system works correctly in realistic scenarios and maintains performance characteristics as the system evolves.