# backend/base.py
from abc import ABC, abstractmethod
from typing import Generic, Optional, TypeVar

from ghsci.spatial.core.datasources.constants import GEOPANDAS

# Type variable for the return value of the load method
T = TypeVar('T')

# Registry for backend implementations
BACKEND_REGISTRY = {}


def register_backend(name: str):
    """
    Register a backend class under the given name.
    """
    def decorator(cls):
        BACKEND_REGISTRY[name] = cls
        return cls
    return decorator


class Backend(ABC, Generic[T]):
    """
    Abstract base class for all backends.

    Backends load data from a specific source (e.g., file, DB).
    They must return data in their native CRS. CRS transformation
    is always handled by the DataSource layer.
    Backend-specific options (e.g., path, db_url, query) should be accessed via self.options.
    """
    supported_resultset_types = [GEOPANDAS]  # Override in subclasses

    def __init__(self, options: dict):
        self.options = options

    @classmethod
    def get_supported_resultset_types(cls) -> list[str]:
        """
        List supported result types for this backend.
        """
        return cls.supported_resultset_types

    @abstractmethod
    def load(self, resultset: str = GEOPANDAS, preprocessing_filter: Optional[str] = None) -> T:
        """
        Load data from the backend.

        Args:
            resultset: Output format (e.g., 'geopandas', 'geoarrow').
            preprocessing_filter: Optional filter expression to apply at the backend level.
        Returns:
            Data in the requested format.
        Raises:
            ValueError if resultset is not supported.
        """
        pass


def list_all_backend_supported_resultset_types() -> dict[str, list[str]]:
    """
    Return a dict of backend names to their supported result types.
    """
    return {
        name: getattr(cls, 'supported_resultset_types', [GEOPANDAS])
        for name, cls in BACKEND_REGISTRY.items()
    }