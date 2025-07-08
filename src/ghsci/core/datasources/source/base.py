# datasource/base.py

from abc import ABC, abstractmethod
from typing import Dict, Any, TypeVar, Generic, Optional, Tuple, Union
import geopandas as gpd
import numpy as np

# Type for backend return values
T = TypeVar('T')

# Registry for DataSource kinds
DATASOURCE_REGISTRY = {}

def register_datasource(kind):
    """Decorator to register a datasource class in the global registry."""
    def decorator(cls):
        DATASOURCE_REGISTRY[kind] = cls
        return cls
    return decorator

class DataSource(ABC, Generic[T]):
    """
    Abstract base class for data sources.
    
    The DataSource serves as the abstraction in the Bridge pattern,
    defining high-level operations while delegating implementation
    details to the Backend classes.
    """
    def __init__(self, backend, cfg: Dict[str, Any]):
        """
        Initialize a data source with a backend implementation.
        
        Args:
            backend: Backend implementation object
            cfg: Configuration dictionary
        """
        self.backend = backend
        self.cfg = cfg

    @abstractmethod
    def load(self, bounds: Optional[Tuple[float, float, float, float]] = None, 
             filter_expr: Optional[str] = None) -> T:
        """
        Load data, applying any source-specific logic.
        
        Args:
            bounds: Optional bounding box (minx, miny, maxx, maxy)
            filter_expr: Optional filter expression
            
        Returns:
            Loaded data in source-specific format
        """
        pass