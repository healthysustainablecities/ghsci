"""
Storage backend registry system.

This module implements a registry pattern for storage backends with both
function-based and decorator-based registration options.
"""

from typing import Dict, Type, Any, TypeVar, Generic, Callable, Optional, cast
from .backends import StorageBackend, MemoryBackend, DuckDBBackend

# Type definitions for better typing support
TBackend = TypeVar('TBackend', bound=StorageBackend)

class BackendRegistry:
    """Backend registry implementing modern Python practices."""
    
    _instance: Optional['BackendRegistry'] = None
    
    def __init__(self):
        """Initialize the registry if not already initialized."""
        if not hasattr(self, '_backends'):
            self._backends: Dict[str, Type[StorageBackend]] = {}
            # Register built-in backends
            self.register("memory", MemoryBackend)
            self.register("duckdb", DuckDBBackend)
    
    def __new__(cls):
        """Ensure singleton pattern for registry."""
        if cls._instance is None:
            cls._instance = super(BackendRegistry, cls).__new__(cls)
            cls._instance._backends = {}
            # Register built-in backends
            cls._instance.register("memory", MemoryBackend)
            cls._instance.register("duckdb", DuckDBBackend)
        return cls._instance
    
    def register(self, name: str, backend_class: Type[TBackend]) -> Type[TBackend]:
        """
        Register a backend class.
        
        Args:
            name: Backend identifier
            backend_class: Storage backend implementation class
            
        Returns:
            The backend class (for decorator support)
        """
        if not issubclass(backend_class, StorageBackend):
            raise TypeError(f"Backend {backend_class} must inherit from StorageBackend")
        self._backends[name] = backend_class
        return backend_class
    
    def get(self, name: str) -> Type[StorageBackend]:
        """
        Get backend class by name.
        
        Args:
            name: Backend identifier
            
        Returns:
            Storage backend class
            
        Raises:
            ValueError: If backend is not registered
        """
        if name not in self._backends:
            raise ValueError(
                f"Unknown backend: {name}. Available: {list(self._backends.keys())}"
            )
        return self._backends[name]
    
    def create(self, name: str, **config) -> StorageBackend:
        """
        Create a backend instance.
        
        Args:
            name: Backend identifier
            **config: Backend configuration options
            
        Returns:
            Initialized backend instance
        """
        backend_class = self.get(name)
        return backend_class(config)
    
    def list(self) -> Dict[str, Type[StorageBackend]]:
        """
        List all registered backends.
        
        Returns:
            Dictionary of backend name to backend class
        """
        return self._backends.copy()


# Global registry singleton
_registry = BackendRegistry()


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