import logging
from typing import Any, Dict, List, Optional

from .base import CacheBackend
from .utils import generate_tile_key

logger = logging.getLogger(__name__)


class CacheManager:
    """Manages multi-tier caching with pluggable backends."""

    def __init__(self, backends: List[CacheBackend], name: str = "default"):
        """Initialize cache manager with ordered backends.

        Args:
            backends: List of cache backends in priority order (L1, L2, ...)
            name: Logical name for this cache (e.g., "tiles", "vectors")
        """
        if not backends:
            raise ValueError("At least one cache backend required")
        self.backends = backends
        self.name = name

    def get_tile(
        self,
        url: str,
        z: int,
        x: int,
        y: int,
        colormap: str,
        rescale: Optional[str],
        tilesize: int,
        ext: str,
        version: Optional[str] = None,
    ) -> Optional[bytes]:
        """Get tile from cache (checks all backends in order)."""
        key = generate_tile_key(url, z, x, y, colormap, rescale, tilesize, ext, version)

        # Check each backend in order
        for i, backend in enumerate(self.backends):
            try:
                data = backend.get(key)
                if data is not None:
                    logger.debug(f"Cache hit in L{i+1} ({backend.__class__.__name__})")
                    # Promote to higher-priority caches
                    self._promote(key, data, i)
                    return data
            except Exception as e:
                logger.warning(
                    f"Cache backend {backend.__class__.__name__} failed: {e}"
                )

        return None

    def put_tile(
        self,
        url: str,
        z: int,
        x: int,
        y: int,
        colormap: str,
        rescale: Optional[str],
        tilesize: int,
        ext: str,
        data: bytes,
        version: Optional[str] = None,
    ) -> None:
        """Store tile in all cache backends."""
        key = generate_tile_key(url, z, x, y, colormap, rescale, tilesize, ext, version)

        for backend in self.backends:
            try:
                backend.put(key, data)
            except Exception as e:
                logger.warning(f"Failed to cache in {backend.__class__.__name__}: {e}")

    def get_bytes(self, key: str) -> Optional[bytes]:
        """Generic get by cache key (for non-tile resources)."""
        for i, backend in enumerate(self.backends):
            try:
                data = backend.get(key)
                if data is not None:
                    self._promote(key, data, i)
                    return data
            except Exception as e:
                logger.warning(
                    f"Cache backend {backend.__class__.__name__} failed: {e}"
                )
        return None

    def put_bytes(self, key: str, data: bytes) -> None:
        """Generic put by cache key (for non-tile resources)."""
        for backend in self.backends:
            try:
                backend.put(key, data)
            except Exception as e:
                logger.warning(f"Failed to cache in {backend.__class__.__name__}: {e}")

    def _promote(self, key: str, data: bytes, from_level: int) -> None:
        """Promote tile to higher-priority caches."""
        for i in range(from_level):
            try:
                self.backends[i].put(key, data)
            except Exception as e:
                logger.warning(f"Failed to promote to L{i+1}: {e}")

    def clear(self) -> Dict[str, int]:
        """Clear all cache backends."""
        results = {}
        for i, backend in enumerate(self.backends):
            try:
                count = backend.clear()
                results[f"L{i+1}_{backend.__class__.__name__}"] = count
            except Exception as e:
                logger.error(f"Failed to clear {backend.__class__.__name__}: {e}")
                results[f"L{i+1}_{backend.__class__.__name__}"] = -1
        return results

    def get_stats(self) -> Dict[str, Any]:
        """Get statistics from all backends (detailed)."""
        stats = {"name": self.name, "backends": []}
        for i, backend in enumerate(self.backends):
            try:
                backend_stats = backend.get_stats()
                backend_stats["level"] = f"L{i+1}"
                stats["backends"].append(backend_stats)
            except Exception as e:
                logger.error(
                    f"Failed to get stats from {backend.__class__.__name__}: {e}"
                )
        return stats

    def stats(self) -> Dict[str, Any]:
        """Return lightweight metrics about this cache."""
        return {
            "name": self.name,
            "backends": [{"type": b.__class__.__name__} for b in self.backends],
        }

    def close(self) -> None:
        """Close all backends."""
        for backend in self.backends:
            try:
                backend.close()
            except Exception as e:
                logger.error(f"Failed to close {backend.__class__.__name__}: {e}")
