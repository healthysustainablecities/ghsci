from abc import ABC, abstractmethod
from typing import Any, Dict, Optional


class CacheBackend(ABC):
    """Abstract interface for tile cache backends."""

    @abstractmethod
    def get(self, key: str) -> Optional[bytes]:
        """Retrieve tile data by key."""
        pass

    @abstractmethod
    def put(self, key: str, data: bytes) -> None:
        """Store tile data with key."""
        pass

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Delete tile by key. Returns True if deleted."""
        pass

    @abstractmethod
    def clear(self) -> int:
        """Clear all cached tiles. Returns count of cleared items."""
        pass

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Check if key exists in cache."""
        pass

    @abstractmethod
    def get_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        pass

    @abstractmethod
    def close(self) -> None:
        """Cleanup resources."""
        pass
