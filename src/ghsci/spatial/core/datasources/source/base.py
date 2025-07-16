# datasource/base.py

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, TypeVar, Generic

from ghsci.spatial.core.datasources.constants import GEOPANDAS
from ghsci.spatial.core.datasources.resultset import ResultSetFactory

T = TypeVar('T')

DATASOURCE_REGISTRY = {}

def register_datasource(type_: str):
    """Register a datasource class under the given type."""
    def decorator(cls):
        DATASOURCE_REGISTRY[type_] = cls
        return cls
    return decorator

class DataSource(ABC, Generic[T]):
    """
    Abstract base class for all data sources.

    DataSources provide a high-level interface and delegate loading to a backend.
    They handle CRS transformation and filtering at the source level.
    All configuration must be provided via the 'options' dictionary, which should contain only source-specific options (e.g., columns, bounds).
    """
    def __init__(self, backend: Any, options: Dict[str, Any]):
        """
        Initialize the data source with a backend and options dictionary.

        Args:
            backend: The backend instance to use for data loading.
            options: Source-specific configuration dictionary (e.g., columns, bounds).
        """
        self.backend = backend
        self.options = options

    def load(
        self,
        resultset: str = GEOPANDAS,
        preprocessing_filter: Optional[str] = None,
        crs: Optional[str] = None,
        postprocessing_filter: Optional[str] = None,
        native: bool = True
    ) -> T:
        """
        Load data, applying any source-specific logic.

        Args:
            resultset: Output format (e.g., 'geopandas', 'geoarrow').
            preprocessing_filter: Filter expression for the backend (e.g., SQL WHERE, API query).
            crs: Output CRS. If set, data is transformed after loading.
            postprocessing_filter: Filter expression for postprocessing (e.g., pandas query).
            native: If True, return the native data object; if False, return the ResultSet wrapper.
        Returns:
            Data in the requested format or the ResultSet wrapper.
        Note:
            Postprocessing (CRS transformation and postprocessing_filter) is handled via the ResultSet.postprocess method for method chaining and clarity.
        """
        # 1. Load raw data from backend (using preprocessing_filter)
        data = self.backend.load(resultset=resultset, preprocessing_filter=preprocessing_filter)
        # 2. Create ResultSet
        result = ResultSetFactory.create(resultset, data)
        # 3. Postprocess (CRS/postprocessing_filter)
        result = result.postprocess(crs=crs, filter=postprocessing_filter)
        # 4. Subclass hook for further customization
        result = self.customize_resultset(result)
        # 5. Return
        if native:
            return result.get_data()
        else:
            return result

    def customize_resultset(self, resultset):
        # Default: no-op, can be overridden by subclasses
        return resultset