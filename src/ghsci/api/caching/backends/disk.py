import hashlib
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from ..base import CacheBackend


class DiskBackend(CacheBackend):
    """Filesystem-based cache backend."""

    def __init__(self, cache_dir: Path, max_age_seconds: int = 86400):
        self.cache_dir = Path(cache_dir) / "tiles"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_age = max_age_seconds
        self._lock = threading.Lock()
        self._stats = {"hits": 0, "misses": 0, "writes": 0}

    def _get_path(self, key: str) -> Path:
        """Get filesystem path for key (with subdirectories for scalability)."""
        # Use first 2 chars as subdirectory (256 buckets)
        subdir = key[:2]
        tile_dir = self.cache_dir / subdir
        tile_dir.mkdir(exist_ok=True)
        return tile_dir / key

    def get(self, key: str) -> Optional[bytes]:
        path = self._get_path(key)
        if path.exists():
            # Check age
            if time.time() - path.stat().st_mtime < self.max_age:
                with self._lock:
                    self._stats["hits"] += 1
                return path.read_bytes()
            else:
                # Expired, delete
                path.unlink(missing_ok=True)

        with self._lock:
            self._stats["misses"] += 1
        return None

    def put(self, key: str, data: bytes) -> None:
        path = self._get_path(key)
        # Atomic write using temp file
        temp_path = path.with_suffix(".tmp")
        temp_path.write_bytes(data)
        temp_path.replace(path)  # Atomic on POSIX

        with self._lock:
            self._stats["writes"] += 1

    def delete(self, key: str) -> bool:
        path = self._get_path(key)
        if path.exists():
            path.unlink()
            return True
        return False

    def clear(self) -> int:
        count = 0
        for subdir in self.cache_dir.iterdir():
            if subdir.is_dir():
                for file in subdir.iterdir():
                    if file.is_file():
                        file.unlink()
                        count += 1
        return count

    def exists(self, key: str) -> bool:
        return self._get_path(key).exists()

    def get_stats(self) -> Dict[str, Any]:
        # Count files
        entries = sum(1 for _ in self.cache_dir.rglob("*") if _.is_file())
        # Calculate size
        size_bytes = sum(
            f.stat().st_size for f in self.cache_dir.rglob("*") if f.is_file()
        )

        with self._lock:
            total = self._stats["hits"] + self._stats["misses"]
            return {
                "backend": "disk",
                "entries": entries,
                "size_mb": round(size_bytes / (1024 * 1024), 2),
                "cache_dir": str(self.cache_dir),
                "hits": self._stats["hits"],
                "misses": self._stats["misses"],
                "writes": self._stats["writes"],
                "hit_rate": self._stats["hits"] / max(1, total),
            }

    def close(self) -> None:
        pass  # No cleanup needed
