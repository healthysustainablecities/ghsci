# Caching Package Unit Tests

Pure unit tests for the GHSCI caching package focusing on isolated functionality testing of individual components.

## Test Structure

```
tests/unit/caching/
├── __init__.py              # Test package marker
├── conftest.py              # Pytest fixtures and configuration
├── test_core.py             # Core caching functionality tests
├── test_utils.py            # Utility function tests
└── README.md               # This file
```

> **Note**: Integration tests and performance tests have been moved to `tests/integration/caching/` to maintain proper separation between unit and integration testing.

## Test Categories

### 1. Core Functionality Tests (`test_core.py`)
- **Cache Key Generation**: Consistency, uniqueness, parameter handling
- **Cache Initialization**: Default values, custom configuration, directory creation
- **Basic Operations**: Cache miss/hit, force refresh, custom expiry
- **Data Type Handling**: xarray, GeoPandas, NetworkX, pickle fallback
- **File Loading**: Format-specific loaders, error handling
- **Cache Management**: Clear, reset, info operations
- **Cleanup Operations**: Expiry-based and size-based cleanup
- **Validation**: Cache validity checks, multiple extensions
- **Edge Cases**: Loader exceptions, concurrent access, special characters

### 2. Utility Functions Tests (`test_utils.py`)
- **Wrapper Functions**: `clear_cache()`, `reset_cache()`, `cache_info()`
- **Global Cache Integration**: Using the global cache instance
- **Error Handling**: Graceful error handling in utilities
- **Integration Workflow**: Complete workflow testing

### 3. Unit Test Focus
These tests focus on isolated functionality:
- **Individual method testing**: Each method tested in isolation
- **Mocked dependencies**: External dependencies are mocked
- **Predictable inputs**: Controlled test data and conditions
- **Fast execution**: Tests complete quickly (< 1 second each)
- **No external resources**: No network, file system dependencies beyond temp dirs

## Test Coverage

### Functional Coverage
- ✅ **100% of public API methods** tested
- ✅ **All data type formats** covered (GeoTIFF, GeoPackage, GraphML, Pickle)
- ✅ **All cache management operations** tested
- ✅ **Error conditions and edge cases** covered
- ✅ **Configuration options** tested

### Code Coverage
- ✅ **Core module**: All classes and methods
- ✅ **Utils module**: All wrapper functions
- ✅ **Error paths**: Exception handling and recovery
- ✅ **Private methods**: Internal functionality testing

### Scenario Coverage
- ✅ **Typical usage patterns**: Normal cache operations
- ✅ **Edge cases**: Unusual inputs, error conditions
- ✅ **Performance scenarios**: High load, large data, many files
- ✅ **Integration scenarios**: Real-world usage patterns

## Running Tests

### Prerequisites
```bash
# Install required packages
pip install pytest pytest-cov

# Ensure you're in the project root
cd /path/to/ghsci
```

### Quick Test Commands
```bash
# Run all unit tests
python3 -m pytest tests/unit/caching/ -v

# Run only fast unit tests
python3 -m pytest tests/unit/caching/ -m "not slow" -v

# Run only core functionality tests
python3 -m pytest tests/unit/caching/test_core.py -v

# Run with coverage
python3 -m pytest tests/unit/caching/ --cov=src.ghsci.caching --cov-report=html -v
```

### Additional Test Options
```bash
# Run fast unit tests only (exclude slow tests)
python3 -m pytest tests/unit/caching/ -m "not slow" -v

# Run specific test file
python3 -m pytest tests/unit/caching/test_core.py -v

# Run tests matching pattern
python3 -m pytest tests/unit/caching/ -k "test_cache_get" -v
```

### Integration and Performance Tests
For integration and performance tests, use:
```bash
# Run integration tests
python3 -m pytest tests/integration/caching/ -v

# Run performance benchmarks
python3 -m pytest tests/integration/caching/ -m "performance" -v
```

## Test Fixtures

### Common Fixtures (from `conftest.py`)
- **`temp_cache_dir`**: Temporary cache directory
- **`clean_cache`**: Clean Cache instance for testing
- **`populated_cache`**: Cache with pre-loaded test data
- **`performance_data`**: Test data for performance tests
- **`mock_expensive_operation`**: Mock expensive operation for testing

### Custom Markers
- **`@pytest.mark.slow`**: Tests that may take several seconds
- **`@pytest.mark.performance`**: Performance benchmark tests
- **`@pytest.mark.integration`**: Integration workflow tests

## Key Test Scenarios

### 1. Basic Caching Workflow
```python
def test_basic_workflow():
    # Cache miss → store → cache hit → same result
    key = cache_key(operation="test")
    result1 = cache.get(key, expensive_loader)  # Cache miss
    result2 = cache.get(key, expensive_loader)  # Cache hit
    assert result1 == result2
```

### 2. Data Type Handling
```python
def test_data_types():
    # Different data types use optimal storage formats
    xarray_data → saved as GeoTIFF (.tif)
    geopandas_data → saved as GeoPackage (.gpkg)
    networkx_data → saved as GraphML (.graphml)
    other_data → saved as compressed pickle (.pkl)
```

### 3. Performance Validation
```python
def test_performance():
    # Cache hits should be orders of magnitude faster
    cache_hit_time << cache_miss_time
    assert speedup > 100  # At least 100x faster
```

### 4. Error Recovery
```python
def test_error_recovery():
    # Corrupted cache files should be handled gracefully
    corrupt_cache_file()
    result = cache.get(key, recovery_loader)  # Should succeed
```

## Performance Benchmarks

Expected performance characteristics:

- **Cache key generation**: < 1ms for typical parameters
- **Cache hits**: < 1ms (sub-millisecond for small data)
- **Cache misses**: Depends on loader function
- **Cleanup operations**: < 5s for 1000 files
- **Concurrent access**: > 100 operations/second
- **Large data**: Reasonable performance up to 1MB objects

## Test Quality Metrics

- **Test Coverage**: > 95% code coverage
- **Edge Case Coverage**: All error conditions tested
- **Performance Coverage**: All critical paths benchmarked
- **Integration Coverage**: Real-world scenarios validated
- **Documentation Coverage**: All public APIs documented and tested

## Continuous Integration

These tests are designed to run in CI/CD environments:

- **Fast execution**: Core tests complete in < 30 seconds
- **Reliable**: No flaky tests, deterministic results
- **Isolated**: Each test uses temporary directories
- **Comprehensive**: Covers all functionality and edge cases
- **Benchmarked**: Performance regression detection

## Contributing

When adding new features to the caching package:

1. **Add corresponding tests** in the appropriate test module
2. **Update test coverage** to include new functionality
3. **Add performance tests** for performance-critical features
4. **Update documentation** in this README
5. **Ensure all tests pass** before submitting changes

The test suite is designed to catch regressions and ensure the caching system remains reliable, performant, and well-tested as it evolves.