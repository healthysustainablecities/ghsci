from abc import ABC, abstractmethod
from typing import Any, TypeVar, Type

T = TypeVar('T', bound='ResultSet')

class ResultSet(ABC):
    """
    Abstract base class for all result set wrappers.
    Resultset-specific options (e.g., compression, output_path) should be accessed via self.options.
    """
    def __init__(self, data: Any, options: dict = {}):
        self.data = data
        self.options = options

    def transform_crs(self, crs, inplace=False):
        """Transform the CRS of the underlying data if supported."""
        if not self.supports_transform_crs():
            raise NotImplementedError("CRS transformation is not supported for this resultset type.")
        raise NotImplementedError("Subclasses supporting CRS transformation must implement this method.")

    def filter(self, expr, inplace=False):
        """Filter the underlying data if supported. Raises NotImplementedError if filtering is not supported."""
        if not self.supports_filter():
            raise NotImplementedError(
                f"Filtering is not supported for {self.__class__.__name__}."
            )
        raise NotImplementedError(
            "Subclasses supporting filtering must implement this method."
        )

    def postprocess(self, crs=None, filter=None, inplace=False):
        """
        Apply CRS transformation and filtering in a chainable way.
        Only applies each operation if supported and if the argument is not None.
        Returns a new instance unless inplace=True.
        Args:
            crs: Target CRS to transform to (if supported).
            filter: Filter expression to apply (if supported).
            inplace: If True, mutate self and return self; otherwise, return a new instance.
        Returns:
            ResultSet: The postprocessed resultset (self or a new instance).
        """
        result = self if inplace else self
        if crs is not None and self.supports_transform_crs():
            result = result.transform_crs(crs, inplace=inplace)
        if filter is not None and self.supports_filter():
            result = result.filter(filter, inplace=inplace)
        return result

    def get_data(self) -> Any:
        """Return the underlying data object."""
        return self.data

    @classmethod
    def supports_transform_crs(cls) -> bool:
        return False

    @classmethod
    def supports_filter(cls) -> bool:
        return False

class ResultSetFactory:
    _registry = {}

    @classmethod
    def register(cls, resultset):
        def decorator(wrapper_cls):
            cls._registry[resultset] = wrapper_cls
            return wrapper_cls
        return decorator

    @classmethod
    def create(cls, resultset, data, options={}):
        if resultset not in cls._registry:
            raise ValueError(f"Unknown result type: {resultset}")
        return cls._registry[resultset](data, options) 