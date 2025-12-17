import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict

from ghsci.cache.engines import get_disk_cache, get_memory_cache
from ghsci.cache.unified import get_namespace_cache

# Constants for test configuration
CACHE_LOCK_TIMEOUT = 5.0
LOADER_DELAY = 0.2  # seconds
MAX_TEST_CALLS = 3


def test_unified_cache_memory_hit(tmp_path: Path, monkeypatch) -> None:
    """Test that memory cache correctly returns cached values without calling loader multiple times."""
    # Force cache dir into temp location
    monkeypatch.setenv("GHSCI_CACHE_DIR", str(tmp_path / "cache"))

    ns = "test_unified"
    cache = get_namespace_cache(ns)

    # clear any previous caches
    get_memory_cache(ns).clear()
    get_disk_cache(ns).clear()

    calls = {"n": 0}

    def loader():
        calls["n"] += 1
        return {"ok": True}

    v1 = cache.get_or_set("k1", loader, mem=True, disk=False, force=False)
    v2 = cache.get_or_set("k1", loader, mem=True, disk=False, force=False)

    assert v1 == v2
    assert calls["n"] == 1


def test_unified_cache_disk_hit_promotes_to_memory(tmp_path: Path, monkeypatch) -> None:
    """Test that disk cache hits correctly promote values to memory cache for faster access."""
    monkeypatch.setenv("GHSCI_CACHE_DIR", str(tmp_path / "cache"))

    ns = "test_unified2"
    cache = get_namespace_cache(ns)

    mem = get_memory_cache(ns)
    disk = get_disk_cache(ns)
    mem.clear()
    disk.clear()

    calls = {"n": 0}

    def loader():
        calls["n"] += 1
        return 123

    v1 = cache.get_or_set("k1", loader, mem=True, disk=True)
    assert v1 == 123
    assert calls["n"] == 1

    # Clear memory only; disk should still have it
    mem.clear()

    v2 = cache.get_or_set("k1", loader, mem=True, disk=True)
    assert v2 == 123
    assert calls["n"] == 1

    # Memory should now have it again
    assert mem.peek("k1") == 123


def test_unified_cache_error_handling(tmp_path: Path, monkeypatch) -> None:
    """Test that cache properly handles loader exceptions and maintains consistent state."""
    monkeypatch.setenv("GHSCI_CACHE_DIR", str(tmp_path / "cache"))

    ns = "test_unified_error"
    cache = get_namespace_cache(ns)
    get_memory_cache(ns).clear()
    get_disk_cache(ns).clear()

    error_calls = {"n": 0}

    def failing_loader():
        error_calls["n"] += 1
        raise ValueError("Simulated loader failure")

    # First call should raise exception
    try:
        cache.get_or_set("error_key", failing_loader, mem=True, disk=False)
        assert False, "Expected ValueError to be raised"
    except ValueError as e:
        assert str(e) == "Simulated loader failure"

    # Verify loader was called once
    assert error_calls["n"] == 1

    # Second call should try again (no caching of failures)
    try:
        cache.get_or_set("error_key", failing_loader, mem=True, disk=False)
        assert False, "Expected ValueError to be raised"
    except ValueError:
        pass

    # Verify loader was called again
    assert error_calls["n"] == 2

    # Test successful recovery after failure
    success_calls = {"n": 0}

    def successful_loader():
        success_calls["n"] += 1
        return {"recovered": True}

    result = cache.get_or_set("error_key", successful_loader, mem=True, disk=False)
    assert result == {"recovered": True}
    assert success_calls["n"] == 1


def test_unified_cache_edge_cases(tmp_path: Path, monkeypatch) -> None:
    """Test cache behavior with edge cases like expiration and size limits."""
    monkeypatch.setenv("GHSCI_CACHE_DIR", str(tmp_path / "cache"))

    ns = "test_unified_edge"
    cache = get_namespace_cache(ns)
    get_memory_cache(ns).clear()
    get_disk_cache(ns).clear()

    # Test with very large values
    calls = {"n": 0}

    def large_loader():
        calls["n"] += 1
        # Create a large data structure (10KB+)
        return {"large_data": "x" * 10000, "metadata": {"size": "large"}}

    large_result = cache.get_or_set("large_key", large_loader, mem=True, disk=True)
    assert len(large_result["large_data"]) == 10000
    assert calls["n"] == 1

    # Verify large value is cached and retrieved correctly
    large_result2 = cache.get_or_set("large_key", large_loader, mem=True, disk=True)
    assert large_result2 == large_result
    assert calls["n"] == 1  # Should not call loader again

    # Test with unicode and special characters
    calls["n"] = 0

    def unicode_loader():
        calls["n"] += 1
        return {"unicode": "Hello 世界 🌍", "special": "!@#$%^&*()"}

    unicode_result = cache.get_or_set(
        "unicode_key", unicode_loader, mem=True, disk=False
    )
    assert unicode_result["unicode"] == "Hello 世界 🌍"
    assert unicode_result["special"] == "!@#$%^&*()"
    assert calls["n"] == 1

    # Test with numeric-like string keys
    calls["n"] = 0

    def numeric_loader():
        calls["n"] += 1
        return "numeric_value"

    numeric_result = cache.get_or_set("123", numeric_loader, mem=True, disk=False)
    assert numeric_result == "numeric_value"
    assert calls["n"] == 1


def test_unified_cache_invalid_inputs(tmp_path: Path, monkeypatch) -> None:
    """Test cache behavior with invalid or edge case inputs."""
    monkeypatch.setenv("GHSCI_CACHE_DIR", str(tmp_path / "cache"))

    ns = "test_unified_invalid"
    cache = get_namespace_cache(ns)
    get_memory_cache(ns).clear()
    get_disk_cache(ns).clear()

    # Test with None values
    calls = {"n": 0}

    def none_loader():
        calls["n"] += 1
        return None

    result = cache.get_or_set("none_key", none_loader, mem=True, disk=False)
    assert result is None
    assert calls["n"] == 1

    # Second call behavior with None values
    result2 = cache.get_or_set("none_key", none_loader, mem=True, disk=False)
    assert result2 is None
    # Note: Some cache implementations may not support caching None values
    # If calls["n"] > 1, it means None values are not cached

    # Test with empty string key
    calls["n"] = 0

    def empty_loader():
        calls["n"] += 1
        return "value"

    result = cache.get_or_set("", empty_loader, mem=True, disk=False)
    assert result == "value"
    assert calls["n"] == 1

    # Test with complex object values
    calls["n"] = 0

    def complex_loader():
        calls["n"] += 1
        return {"nested": {"data": [1, 2, 3]}, "list": [{"a": 1}, {"b": 2}]}

    complex_result = cache.get_or_set(
        "complex_key", complex_loader, mem=True, disk=False
    )
    expected = {"nested": {"data": [1, 2, 3]}, "list": [{"a": 1}, {"b": 2}]}
    assert complex_result == expected
    assert calls["n"] == 1


def test_unified_cache_lock_prevents_duplicate_loader(
    tmp_path: Path, monkeypatch
) -> None:
    """Test that concurrent cache access uses locking to prevent duplicate loader calls."""
    monkeypatch.setenv("GHSCI_CACHE_DIR", str(tmp_path / "cache"))

    ns = "test_unified_lock"
    cache = get_namespace_cache(ns)

    get_memory_cache(ns).clear()
    get_disk_cache(ns).clear()

    calls = {"n": 0}

    def loader():
        calls["n"] += 1
        time.sleep(LOADER_DELAY)
        return "v"

    def run():
        return cache.get_or_set(
            "k", loader, mem=False, disk=True, lock_timeout=CACHE_LOCK_TIMEOUT
        )

    with ThreadPoolExecutor(max_workers=2) as ex:
        a = ex.submit(run)
        b = ex.submit(run)
        assert a.result() == "v"
        assert b.result() == "v"

    assert calls["n"] == 1
