"""
Storage backend registry system.

Simplified registry pattern for storage backends with direct function access.
"""

from typing import Dict, Type, Any, TypeVar, Generic, Callable
from .backends import StorageBackend, MemoryBackend, DuckDBBackend

# Type definitions
TBackend = TypeVar('TBackend', bound=StorageBackend)

class BackendRegistry:
    """Simplified backend registry without singleton complexity."""
    
    def __init__(self):
        """Initialize with built-in backends."""
        self._backends: Dict[str, Type[StorageBackend]] = {
            "memory": MemoryBackend,
            "duckdb": DuckDBBackend,
        }
    
    def register(self, name: str, backend_class: Type[TBackend]) -> Type[TBackend]:
        """Register a backend class."""
        if not issubclass(backend_class, StorageBackend):
            raise TypeError(f"Backend {backend_class} must inherit from StorageBackend")
        self._backends[name] = backend_class
        return backend_class
    
    def get(self, name: str) -> Type[StorageBackend]:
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
    
    def list(self) -> Dict[str, Type[StorageBackend]]:
        """List all registered backends."""
        return self._backends.copy()

# Global registry instance
_registry = BackendRegistry()

# Public API functions
def get_backend(name: str) -> Type[StorageBackend]:
    """Get a backend class by name."""
    return _registry.get(name)

def create_backend(name: str, **config) -> StorageBackend:
    """Create a backend instance."""
    return _registry.create(name, **config)

def list_backends() -> Dict[str, Type[StorageBackend]]:
    """List all registered backends."""
    return _registry.list()

def register_backend(name: str, backend_class: Type[StorageBackend]) -> None:
    """Register a backend class."""
    _registry.register(name, backend_class)

def register(name: str) -> Callable[[Type[TBackend]], Type[TBackend]]:
    """
    Register backend decorator.
    
    Example:
        @register("custom")
        class CustomBackend(StorageBackend):
            ...
    """
    def decorator(backend_class: Type[TBackend]) -> Type[TBackend]:
        return _registry.register(name, backend_class)
    return decorator


# Public API functions
def get_backend(name: str) -> Type[StorageBackend]:
    """Get a backend class by name."""
    return _registry.get(name)

def create_backend(name: str, **config) -> StorageBackend:
    """Create a backend instance."""
    return _registry.create(name, **config)

def list_backends() -> Dict[str, Type[StorageBackend]]:
    """List all registered backends."""
    return _registry.list()

# Explicit registration function
def register_backend(name: str, backend_class: Type[StorageBackend]) -> None:
    """Register a backend class."""
    _registry.register(name, backend_class)