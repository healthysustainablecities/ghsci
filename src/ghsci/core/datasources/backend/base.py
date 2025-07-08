# backend/base.py

from abc import ABC, abstractmethod
from typing import Dict, Any, Optional, Tuple, TypeVar, Generic

# Type variable for the return value of the load method
T = TypeVar('T')

# Registry for Backend implementations
BACKEND_REGISTRY = {}

def register_backend(name):
    """Decorator to register a backend class in the global registry."""
    def decorator(cls):
        BACKEND_REGISTRY[name] = cls
        return cls
    return decorator

class Backend(ABC, Generic[T]):
    """
    Abstract base class for backends in the Bridge pattern.
    
    Backends are responsible for the actual data loading implementation
    while the DataSource classes provide the abstraction layer.
    """
    @abstractmethod
    def load(self, bounds: Optional[Tuple[float, float, float, float]] = None, 
             tags: Optional[str] = None) -> T:
        """
        Load data from the underlying source.
        
        Args:
            bounds: Optional bounding box (minx, miny, maxx, maxy)
            tags: Optional filter tags or expressions
            
        Returns:
            Loaded data in backend-specific format
        """
        pass