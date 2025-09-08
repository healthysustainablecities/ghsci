"""
Pytest configuration and fixtures for caching tests.

Provides common fixtures and configuration for all caching tests.
"""

import os
import sys
import tempfile
from pathlib import Path

import pytest

# Add project root to Python path for imports
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from src.ghsci.caching.core import Cache


@pytest.fixture
def temp_cache_dir():
    """Provide a temporary cache directory that's cleaned up after test."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        yield Path(tmp_dir)


@pytest.fixture
def clean_cache(temp_cache_dir):
    """Provide a clean Cache instance for testing."""
    return Cache(
        cache_dir=str(temp_cache_dir),
        auto_cleanup=False,  # Disable auto-cleanup for predictable testing
        max_age_days=30,
        max_size_gb=1.0,
        compression=True,
    )


@pytest.fixture
def populated_cache(clean_cache):
    """Provide a Cache instance with some test data already cached."""
    # Add some test data
    test_data = [
        ("test1", {"data": "value1", "number": 1}),
        ("test2", {"data": "value2", "number": 2}),
        ("test3", {"data": "value3", "number": 3}),
    ]

    for key, data in test_data:
        clean_cache.get(key, lambda d=data: d)

    return clean_cache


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
                "arrays": [{"id": i, "value": f"item_{i}"} for i in range(100)],
            }
        },
    }


@pytest.fixture
def mock_expensive_operation():
    """Provide a mock expensive operation for testing."""
    import time

    call_count = {"count": 0}

    def expensive_op(delay=0.01, data="test_data"):
        call_count["count"] += 1
        time.sleep(delay)
        return {
            "data": data,
            "call_number": call_count["count"],
            "timestamp": time.time(),
        }

    expensive_op.call_count = call_count
    return expensive_op


# Configure pytest markers for different test categories
def pytest_configure(config):
    """Configure custom pytest markers."""
    config.addinivalue_line(
        "markers", "slow: marks tests as slow (may take several seconds)"
    )


def pytest_collection_modifyitems(config, items):
    """Automatically mark tests based on their names."""
    for item in items:
        # Mark slow tests
        if any(
            keyword in item.nodeid.lower()
            for keyword in ["concurrent", "large_data", "stress"]
        ):
            item.add_marker(pytest.mark.slow)
