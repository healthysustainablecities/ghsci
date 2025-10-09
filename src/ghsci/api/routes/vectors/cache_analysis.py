"""Simple in-memory cache for data analysis results.

This module provides a lightweight caching solution for data analysis results
without requiring external dependencies like Redis.
"""

import logging
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class AnalysisCache:
    """Simple in-memory cache for data analysis results."""

    def __init__(self, default_ttl: int = 3600):
        """
        Initialize the cache.

        Args:
            default_ttl: Default time-to-live in seconds (default: 1 hour)
        """
        self._cache: Dict[str, Dict[str, Any]] = {}
        self.default_ttl = default_ttl
        self._cleanup_threshold = 1000  # Clean up when cache gets this large

    def get(self, key: str) -> Optional[Any]:
        """
        Get a value from the cache.

        Args:
            key: Cache key

        Returns:
            Cached value or None if not found/expired
        """
        if key not in self._cache:
            return None

        entry = self._cache[key]

        # Check if expired
        if time.time() > entry["expires"]:
            del self._cache[key]
            logger.debug(f"Cache entry expired for key: {key}")
            return None

        # Update access time for LRU-like behavior
        entry["last_accessed"] = time.time()
        logger.debug(f"Cache hit for key: {key}")
        return entry["value"]

    def set(self, key: str, value: Any, ttl: Optional[int] = None) -> None:
        """
        Set a value in the cache.

        Args:
            key: Cache key
            value: Value to cache
            ttl: Time-to-live in seconds (uses default if None)
        """
        if ttl is None:
            ttl = self.default_ttl

        self._cache[key] = {
            "value": value,
            "expires": time.time() + ttl,
            "last_accessed": time.time(),
        }

        logger.debug(f"Cached value for key: {key} (TTL: {ttl}s)")

        # Cleanup if cache is getting too large
        if len(self._cache) > self._cleanup_threshold:
            self._cleanup()

    def delete(self, key: str) -> bool:
        """
        Delete a value from the cache.

        Args:
            key: Cache key

        Returns:
            True if key was found and deleted, False otherwise
        """
        if key in self._cache:
            del self._cache[key]
            logger.debug(f"Deleted cache entry for key: {key}")
            return True
        return False

    def clear(self) -> int:
        """
        Clear all cache entries.

        Returns:
            Number of entries cleared
        """
        count = len(self._cache)
        self._cache.clear()
        logger.info(f"Cleared {count} cache entries")
        return count

    def _cleanup(self) -> None:
        """Remove expired entries and old entries if cache is too large."""
        current_time = time.time()

        # Remove expired entries
        expired_keys = [
            key for key, entry in self._cache.items() if current_time > entry["expires"]
        ]

        for key in expired_keys:
            del self._cache[key]

        if expired_keys:
            logger.debug(f"Cleaned up {len(expired_keys)} expired entries")

        # If still too large, remove oldest entries
        if len(self._cache) > self._cleanup_threshold:
            # Sort by last accessed time and remove oldest 20%
            sorted_entries = sorted(
                self._cache.items(), key=lambda x: x[1]["last_accessed"]
            )

            to_remove = int(len(sorted_entries) * 0.2)
            for key, _ in sorted_entries[:to_remove]:
                del self._cache[key]

            logger.debug(f"Cleaned up {to_remove} old entries due to size limit")

    def stats(self) -> Dict[str, Any]:
        """
        Get cache statistics.

        Returns:
            Dictionary with cache statistics
        """
        current_time = time.time()
        active_entries = sum(
            1 for entry in self._cache.values() if current_time <= entry["expires"]
        )

        return {
            "total_entries": len(self._cache),
            "active_entries": active_entries,
            "expired_entries": len(self._cache) - active_entries,
            "cleanup_threshold": self._cleanup_threshold,
            "default_ttl": self.default_ttl,
        }


# Global cache instance
analysis_cache = AnalysisCache(default_ttl=3600)  # 1 hour default TTL
