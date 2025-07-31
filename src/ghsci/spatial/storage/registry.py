"""
Storage backend registry system.

Provides centralized registry for storage backends with explicit
backend selection by the user.
"""

from typing import Dict, Type, Optional, Any
from .backends import StorageBackend, MemoryBackend, DuckDBBackend


class StorageRegistry:
    """
    Registry for storage backends with explicit selection.
    
    Users must explicitly specify which backend to use.
    No automatic selection based on file size or type.
    """
    
    def __init__(self):
        self._backends: Dict[str, Type[StorageBackend]] = {}
        self._register_builtin_backends()
    
    def _register_builtin_backends(self):
        """Register built-in storage backends."""
        self.register("memory", MemoryBackend)
        self.register("duckdb", DuckDBBackend)
    
    def register(self, name: str, backend_class: Type[StorageBackend]):
        """Register a new storage backend."""
        if not issubclass(backend_class, StorageBackend):
            raise TypeError(f"Backend {backend_class} must inherit from StorageBackend")
        self._backends[name] = backend_class
    
    def get(self, name: str) -> Type[StorageBackend]:
        """Get a backend by name."""
        if name not in self._backends:
            raise ValueError(f"Unknown backend: {name}. Available: {list(self._backends.keys())}")
        return self._backends[name]
    
    def list(self) -> Dict[str, Type[StorageBackend]]:
        """List all registered backends."""
        return self._backends.copy()
    
    def create(self, 
                      backend_name: str,
                      **config) -> StorageBackend:
        """
        Create a backend instance.
        
        Args:
            backend_name: Name of backend to create (required)
            **config: Backend configuration
            
        Returns:
            Storage backend instance
            
        Raises:
            ValueError: If backend_name is not specified
        """
        if not backend_name:
            raise ValueError("backend_name is required. Available backends: " + 
                           ", ".join(self._backends.keys()))
        
        backend_class = self.get(backend_name)
        return backend_class(config)


# Global registry instance
_registry = StorageRegistry()


def register_backend(name: str, backend_class: Type[StorageBackend]):
    """Register a storage backend globally."""
    _registry.register(name, backend_class)


def get_backend(name: str) -> Type[StorageBackend]:
    """Get a storage backend class by name."""
    return _registry.get(name)


def create(backend_name: str, **config) -> StorageBackend:
    """Create a storage backend instance."""
    return _registry.create(backend_name, **config)


def list() -> Dict[str, Type[StorageBackend]]:
    """List all available backends."""
    return _registry.list()