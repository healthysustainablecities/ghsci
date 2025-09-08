"""Caching utilities for vector tile service.

This module provides thread-safe LRU caching for vector tiles with:
- Configurable cache size and TTL
- Automatic eviction of expired entries
- Statistics tracking for cache performance
- Thread-safe operations for concurrent access
"""

import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from ghsci.settings import settings


class LRUCache:
    """Thread-safe LRU cache implementation."""

    def __init__(self, max_size: int = 1000, max_age: int = 300):
        self.max_size = max_size
        self.max_age = max_age
        self._cache: OrderedDict[str, Tuple[bytes, float]] = OrderedDict()
        self._lock = threading.Lock()
        self._stats: Dict[str, Any] = {"hits": 0, "misses": 0, "size": 0}

    def get(self, key: str) -> Optional[bytes]:
        """Get cached item if it exists and is not expired."""
        with self._lock:
            if key in self._cache:
                data, timestamp = self._cache[key]
                if time.time() - timestamp < self.max_age:
                    # Move to end (most recently used)
                    self._cache.move_to_end(key)
                    self._stats["hits"] += 1
                    return data
                else:
                    # Remove expired item
                    del self._cache[key]
                    self._stats["size"] -= 1
            self._stats["misses"] += 1
            return None

    def put(self, key: str, data: bytes) -> None:
        """Put item in cache with LRU eviction."""
        with self._lock:
            # Remove oldest items if cache is full
            if len(self._cache) >= self.max_size:
                self._cache.popitem(last=False)
                self._stats["size"] -= 1

            self._cache[key] = (data, time.time())
            self._stats["size"] += 1

    def clear(self) -> int:
        """Clear all cache entries. Returns number of cleared entries."""
        with self._lock:
            cleared = len(self._cache)
            self._cache.clear()
            self._stats["size"] = 0
            return cleared

    def get_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        with self._lock:
            stats = self._stats.copy()
            stats["current_entries"] = len(self._cache)
            stats["hit_rate"] = float(stats["hits"]) / max(
                1, stats["hits"] + stats["misses"]
            )
            return stats


# Global cache instance
_tile_cache = LRUCache(
    max_size=getattr(settings.core, "vector_tile_cache_size", 1000),
    max_age=getattr(settings.core, "vector_tile_cache_age", 300),
)


def get_cached_tile(cache_key: str) -> Optional[bytes]:
    """Get cached tile data."""
    return _tile_cache.get(cache_key)


def cache_tile(cache_key: str, tile_data: bytes) -> None:
    """Cache tile data."""
    _tile_cache.put(cache_key, tile_data)


def clear_cache() -> int:
    """Clear all cached tiles. Returns number of cleared entries."""
    return _tile_cache.clear()
