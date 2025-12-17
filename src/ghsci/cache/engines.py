"""Cache engines: memory (cachetools) and disk (diskcache) wrappers."""

import logging
import shutil
import sys
import threading
from pathlib import Path
from typing import Any, Optional

try:
    import cachetools
except ImportError:
    cachetools = None  # type: ignore

try:
    import diskcache
except ImportError:
    diskcache = None  # type: ignore

from ghsci.cache.config import CacheConfig
from ghsci.cache.metrics import (
    record_bytes_read,
    record_bytes_written,
    record_cache_error,
    record_cache_hit,
    record_cache_miss,
    record_cache_set,
)

logger = logging.getLogger(__name__)

# Global cache instances per namespace
_memory_caches: dict[str, Any] = {}
_disk_caches: dict[str, Any] = {}
_global_lock = threading.Lock()


def _get_cache_config() -> CacheConfig:
    """Get cache configuration from CoreConfig (no user config dependency)."""
    # IMPORTANT: caching is a core/system concern. Do not call get_settings() here
    # (it loads config.yaml / user config and breaks job determinism boundaries).
    from ghsci.settings.core_config import CoreConfig

    return CoreConfig().cache


def _check_disk_space(cache_dir: Path, required_gb: float = 0.1) -> bool:
    """Check if sufficient disk space is available."""
    try:
        stat = shutil.disk_usage(cache_dir)
        free_gb = stat.free / (1024**3)
        return free_gb >= required_gb
    except Exception as e:
        logger.warning(f"Failed to check disk space: {e}")
        return True  # Assume OK if we can't check


class ThreadSafeLRUCache:
    """Thread-safe wrapper around cachetools LRU/TTL caches.

    Stores Python objects in-memory. TTL behaviour (if enabled) is configured
    per-namespace via CacheConfig.memory[namespace].ttl_seconds.
    """

    def __init__(self, maxsize: int, ttl_seconds: Optional[int] = None):
        if cachetools is None:
            raise ImportError("cachetools is required for memory caching")
        if ttl_seconds is not None:
            self._cache = cachetools.TTLCache(maxsize=maxsize, ttl=ttl_seconds)
        else:
            self._cache = cachetools.LRUCache(maxsize=maxsize)
        self._lock = threading.Lock()

    def get(self, key: str, default: Any = None) -> Any:
        """Get value from cache."""
        with self._lock:
            try:
                value = self._cache.get(key, default)
                if value is not default:
                    record_cache_hit("memory", key)
                    return value
                record_cache_miss("memory", key)
                return default
            except Exception as e:
                logger.warning(f"Cache get failed for key {key}: {e}")
                record_cache_miss("memory", key)
                return default

    def set(self, key: str, value: Any) -> None:
        """Set value in cache."""
        with self._lock:
            try:
                self._cache[key] = value
                record_cache_set("memory", key)
            except Exception as e:
                logger.warning(f"Cache set failed for key {key}: {e}")

    def peek(self, key: str, default: Any = None) -> Any:
        """Peek at value without affecting LRU order."""
        with self._lock:
            try:
                if hasattr(self._cache, "peek"):
                    value = self._cache.peek(key, default)
                else:
                    value = self._cache.get(key, default)
                if value is not default:
                    record_cache_hit("memory", key)
                else:
                    record_cache_miss("memory", key)
                return value
            except Exception as e:
                logger.warning(f"Cache peek failed for key {key}: {e}")
                record_cache_miss("memory", key)
                return default

    def clear(self) -> None:
        """Clear all entries."""
        with self._lock:
            self._cache.clear()

    def __contains__(self, key: str) -> bool:
        """Check if key exists."""
        with self._lock:
            return key in self._cache

    def __len__(self) -> int:
        """Get number of entries."""
        with self._lock:
            return len(self._cache)


def get_memory_cache(namespace: str) -> ThreadSafeLRUCache:
    """Get or create memory cache for namespace."""
    if cachetools is None:
        raise ImportError("cachetools is required for memory caching")

    config = _get_cache_config()

    if namespace not in config.namespaces:
        logger.warning(f"Namespace {namespace} not in allowed list, using anyway")

    with _global_lock:
        if namespace not in _memory_caches:
            mem_config = config.get_memory_config(namespace)
            _memory_caches[namespace] = ThreadSafeLRUCache(
                maxsize=mem_config.maxsize, ttl_seconds=mem_config.ttl_seconds
            )
            logger.debug(f"Created memory cache for namespace: {namespace}")

        return _memory_caches[namespace]


class ThreadSafeDiskCache:
    """Thread-safe wrapper around diskcache.Cache with error handling.

    Stores Python objects using diskcache's pickle-based serialization.
    TTL is supported per write via the expire parameter.
    Disk space is managed via size_limit and cull_limit.
    """

    def __init__(self, cache_dir: Path, size_limit: int, cull_limit: int = 10):
        if diskcache is None:
            raise ImportError("diskcache is required for disk caching")

        self.cache_dir = cache_dir
        self.size_limit = size_limit
        self.cull_limit = cull_limit

        # Health checks before creating cache
        if not self._check_cache_dir_permissions(cache_dir):
            raise PermissionError(f"Cache directory not accessible: {cache_dir}")

        if not _check_disk_space(cache_dir):
            logger.warning(f"Low disk space for cache: {cache_dir}")

        # diskcache is already thread-safe, but we add error handling
        self._cache = diskcache.Cache(
            str(cache_dir),
            size_limit=size_limit,
            cull_limit=cull_limit,
        )

    @staticmethod
    def _check_cache_dir_permissions(cache_dir: Path) -> bool:
        """Check if cache directory is accessible."""
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            test_file = cache_dir / ".test_write"
            test_file.write_text("test")
            test_file.unlink()
            return True
        except Exception as e:
            logger.warning(f"Cache directory not accessible: {e}")
            return False

    def get(self, key: str, default: Any = None) -> Any:
        """Get value from cache."""
        try:
            value = self._cache.get(key, default)
            if value is not default:
                record_cache_hit("disk", key)
                # Best-effort bytes tracking
                try:
                    record_bytes_read("disk", sys.getsizeof(value))
                except Exception:
                    pass
                return value
            record_cache_miss("disk", key)
            return default
        except Exception as e:
            logger.warning(f"[disk] get failed for key {key[:50]}: {e}")
            record_cache_miss("disk", key)
            record_cache_error("disk", type(e).__name__)
            # Try to remove corrupted entry
            try:
                if key in self._cache:
                    del self._cache[key]
            except Exception as cleanup_error:
                logger.error(
                    f"[disk] Failed to remove corrupted entry {key[:50]}: {cleanup_error}"
                )
                record_cache_error("disk", type(cleanup_error).__name__)
            return default

    def set(self, key: str, value: Any, ttl_seconds: Optional[int] = None) -> None:
        """Set value in cache.

        Args:
            key: Cache key
            value: Python object to store (pickled by diskcache)
            ttl_seconds: Optional TTL in seconds (None = no expiry)
        """
        try:
            # Check disk space before writing
            if not _check_disk_space(self.cache_dir):
                logger.warning("Low disk space, skipping cache write")
                return

            # Use diskcache native set API to support TTL
            if hasattr(self._cache, "set"):
                self._cache.set(key, value, expire=ttl_seconds)
            else:
                # Fallback (older diskcache): assignment (no TTL support)
                self._cache[key] = value
            record_cache_set("disk", key)
            # Best-effort bytes tracking
            try:
                record_bytes_written("disk", sys.getsizeof(value))
            except Exception:
                pass
        except (IOError, PermissionError, OSError) as e:
            logger.warning(f"[disk] set failed for key {key[:50]}: {e}")
        except Exception as e:
            logger.warning(f"[disk] unexpected error in set for key {key[:50]}: {e}")

    def peek(self, key: str, default: Any = None) -> Any:
        """Peek at value without affecting access time."""
        try:
            # diskcache doesn't have peek, so we use get
            value = self._cache.get(key, default)
            if value is not default:
                record_cache_hit("disk", key)
            else:
                record_cache_miss("disk", key)
            return value
        except Exception as e:
            logger.warning(f"[disk] peek failed for key {key[:50]}: {e}")
            record_cache_miss("disk", key)
            return default

    def clear(self) -> None:
        """Clear all entries."""
        try:
            self._cache.clear()
        except Exception as e:
            logger.warning(f"Disk cache clear failed: {e}")

    def __contains__(self, key: str) -> bool:
        """Check if key exists."""
        try:
            return key in self._cache
        except Exception:
            return False

    def __len__(self) -> int:
        """Get number of entries."""
        try:
            return len(self._cache)
        except Exception:
            return 0

    def close(self) -> None:
        """Close the cache."""
        try:
            self._cache.close()
        except Exception:
            pass


def get_disk_cache(namespace: str) -> ThreadSafeDiskCache:
    """Get or create disk cache for namespace."""
    if diskcache is None:
        raise ImportError("diskcache is required for disk caching")

    config = _get_cache_config()

    if namespace not in config.namespaces:
        logger.warning(f"Namespace {namespace} not in allowed list, using anyway")

    with _global_lock:
        if namespace not in _disk_caches:
            disk_config = config.disk
            cache_dir = disk_config.dir / namespace
            size_limit = int(
                disk_config.size_gb_soft_cap * 1024**3
            )  # Convert GB to bytes

            _disk_caches[namespace] = ThreadSafeDiskCache(
                cache_dir=cache_dir, size_limit=size_limit
            )
            logger.debug(
                f"Created disk cache for namespace: {namespace} at {cache_dir}"
            )

        return _disk_caches[namespace]
