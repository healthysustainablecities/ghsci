"""
Storage backend registry system.

Simplified registry pattern for storage backends with direct function access.
"""

from __future__ import annotations

from typing import Callable, TypeVar

from .backends import DuckDBBackend, MemoryBackend, StorageBackend

# Type definitions
TBackend = TypeVar("TBackend", bound=StorageBackend)


class BackendRegistry:
    """Simplified backend registry without singleton complexity."""

    def __init__(self):
        """Initialize with built-in backends."""
        self._backends: dict[str, type[StorageBackend]] = {
            "memory": MemoryBackend,
            "duckdb": DuckDBBackend,
        }

    def register(self, name: str, backend_class: type[TBackend]) -> type[TBackend]:
        """Register a backend class."""
        if not issubclass(backend_class, StorageBackend):
            raise TypeError(f"Backend {backend_class} must inherit from StorageBackend")
        self._backends[name] = backend_class
        return backend_class

    def get(self, name: str) -> type[StorageBackend]:
        """Get backend class by name."""
        if name not in self._backends:
            raise ValueError(
                f"Unknown backend: {name}. Available: {list(self._backends.keys())}"
            )
        return self._backends[name]

    def create(self, name: str, **config) -> StorageBackend:
        """Create a backend instance."""
        backend_class = self.get(name)
        return backend_class(config)

    def list(self) -> dict[str, type[StorageBackend]]:
        """List all registered backends."""
        return self._backends.copy()


# Global registry instance
_registry = BackendRegistry()


# Public API functions
def get_backend(name: str) -> type[StorageBackend]:
    """Get a backend class by name."""
    return _registry.get(name)


def create_backend(name: str, **config) -> StorageBackend:
    """Create a backend instance."""
    return _registry.create(name, **config)


def list_backends() -> dict[str, type[StorageBackend]]:
    """List all registered backends."""
    return _registry.list()


def register_backend(name: str, backend_class: type[StorageBackend]) -> None:
    """Register a backend class."""
    _registry.register(name, backend_class)


def register(name: str) -> Callable[[type[TBackend]], type[TBackend]]:
    """
    Register backend decorator.

    Example:
        @register("custom")
        class CustomBackend(StorageBackend):
            ...
    """

    def decorator(backend_class: type[TBackend]) -> type[TBackend]:
        return _registry.register(name, backend_class)

    return decorator
