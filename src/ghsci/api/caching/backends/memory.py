import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

from ..base import CacheBackend


class MemoryBackend(CacheBackend):
    """In-memory LRU cache backend."""

    def __init__(self, max_size: int = 500, max_age_seconds: int = 3600):
        self.max_size = max_size
        self.max_age = max_age_seconds
        self._cache: OrderedDict[str, Tuple[bytes, float]] = OrderedDict()
        self._lock = threading.Lock()
        self._stats = {"hits": 0, "misses": 0, "evictions": 0}

    def get(self, key: str) -> Optional[bytes]:
        with self._lock:
            if key in self._cache:
                data, timestamp = self._cache[key]
                # Check expiration
                if time.time() - timestamp < self.max_age:
                    self._cache.move_to_end(key)  # LRU update
                    self._stats["hits"] += 1
                    return data
                else:
                    # Expired
                    del self._cache[key]
                    self._stats["evictions"] += 1
            self._stats["misses"] += 1
            return None

    def put(self, key: str, data: bytes) -> None:
        with self._lock:
            # Evict oldest if at capacity
            if len(self._cache) >= self.max_size and key not in self._cache:
                self._cache.popitem(last=False)
                self._stats["evictions"] += 1
            self._cache[key] = (data, time.time())

    def delete(self, key: str) -> bool:
        with self._lock:
            if key in self._cache:
                del self._cache[key]
                return True
            return False

    def clear(self) -> int:
        with self._lock:
            count = len(self._cache)
            self._cache.clear()
            return count

    def exists(self, key: str) -> bool:
        with self._lock:
            return key in self._cache

    def get_stats(self) -> Dict[str, Any]:
        with self._lock:
            total = self._stats["hits"] + self._stats["misses"]
            return {
                "backend": "memory",
                "entries": len(self._cache),
                "max_size": self.max_size,
                "hits": self._stats["hits"],
                "misses": self._stats["misses"],
                "evictions": self._stats["evictions"],
                "hit_rate": self._stats["hits"] / max(1, total),
            }

    def close(self) -> None:
        with self._lock:
            self._cache.clear()
