"""
Pytest configuration and fixtures for caching integration tests.

Provides fixtures and configuration for integration and performance testing.
"""

import tempfile
import pytest
import sys
import os
from pathlib import Path

# Add project root to Python path for imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.ghsci.caching.core import Cache


@pytest.fixture
def temp_cache_dir():
    """Provide a temporary cache directory that's cleaned up after test."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        yield Path(tmp_dir)


@pytest.fixture
def integration_cache(temp_cache_dir):
    """Provide a Cache instance configured for integration testing."""
    return Cache(
        cache_dir=str(temp_cache_dir),
        auto_cleanup=True,  # Enable auto-cleanup for integration tests
        max_age_days=30,
        max_size_gb=1.0,
        compression=True
    )


@pytest.fixture
def performance_cache(temp_cache_dir):
    """Provide a Cache instance configured for performance testing."""
    return Cache(
        cache_dir=str(temp_cache_dir),
        auto_cleanup=False,  # Disable for predictable performance testing
        max_age_days=30,
        max_size_gb=10.0,  # Larger limit for performance tests
        compression=True
    )


@pytest.fixture(scope="session")
def performance_data():
    """Provide test data for performance tests."""
    return {
        "small": {"data": "small_value"},
        "medium": {"data": "x" * 1000, "list": list(range(100))},
        "large": {"data": "x" * 100000, "list": list(range(10000))},
        "complex": {
            "nested": {
                "level1": {"level2": {"data": list(range(1000))}},
                "arrays": [{"id": i, "value": f"item_{i}"} for i in range(100)]
            }
        }
    }


@pytest.fixture
def mock_expensive_operation():
    """Provide a mock expensive operation for integration testing."""
    import time
    
    call_count = {"count": 0}
    
    def expensive_op(delay=0.01, data="test_data"):
        call_count["count"] += 1
        time.sleep(delay)
        return {
            "data": data,
            "call_number": call_count["count"],
            "timestamp": time.time()
        }
    
    expensive_op.call_count = call_count
    return expensive_op


# Configure pytest markers for integration tests
def pytest_configure(config):
    """Configure custom pytest markers."""
    config.addinivalue_line(
        "markers", 
        "slow: marks tests as slow (may take several seconds)"
    )
    config.addinivalue_line(
        "markers",
        "performance: marks tests as performance benchmarks"
    )
    config.addinivalue_line(
        "markers",
        "integration: marks tests as integration tests"
    )


def pytest_collection_modifyitems(config, items):
    """Automatically mark tests based on their names and location."""
    for item in items:
        # Mark all tests in this directory as integration tests
        item.add_marker(pytest.mark.integration)
        
        # Mark performance tests
        if "performance" in item.nodeid.lower() or "benchmark" in item.nodeid.lower():
            item.add_marker(pytest.mark.performance)
        
        # Mark slow tests
        if any(keyword in item.nodeid.lower() for keyword in ["concurrent", "large_data", "stress", "scalability"]):
            item.add_marker(pytest.mark.slow)