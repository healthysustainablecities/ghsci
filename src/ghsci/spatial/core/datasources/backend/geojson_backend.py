import json
import os
import geopandas as gpd
from typing import Optional, Any
from .base import Backend, register_backend
from jsonschema import validate as jsonschema_validate, ValidationError as JsonSchemaValidationError
from ghsci.spatial.core.datasources.constants import GEOPANDAS

@register_backend('geojson')
class GeoJSONBackend(Backend[Any]):
    """
    Backend for loading vector data from a GeoJSON file.
    """
    supported_resultset_types = [GEOPANDAS]

    GEOJSON_SCHEMA = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["type"],
        "properties": {
            "type": {"enum": ["FeatureCollection", "Feature"]},
            "features": {"type": "array"},
            "geometry": {"type": ["object", "null"]},
            "properties": {"type": ["object", "null"]}
        },
        "additionalProperties": True
    }

    def __init__(self, options: dict):
        """
        Initialize GeoJSONBackend with backend options dict.
        Requires 'path' (str).
        """
        self.options = options
        self.path: str = str(self.options.get('path'))
        if not self.path:
            raise ValueError("GeoJSONBackend: 'path' must be a non-empty string in backend config.")
        self._validate_geojson()

    def _validate_geojson(self) -> None:
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"GeoJSON file not found: {self.path}")
        try:
            with open(self.path, 'r') as f:
                data = json.load(f)
            jsonschema_validate(instance=data, schema=self.GEOJSON_SCHEMA)
        except JsonSchemaValidationError as e:
            raise ValueError(f"Invalid GeoJSON file (schema validation failed): {self.path}\n{e}")
        except Exception as e:
            raise ValueError(f"Invalid GeoJSON file: {self.path}\n{e}")

    def load(self, resultset: str = GEOPANDAS, preprocessing_filter: Optional[str] = None) -> Any:
        """
        Load data from the GeoJSON file.

        Args:
            resultset: Output format (only 'geopandas' is supported).
            preprocessing_filter: Optional filter expression (not supported for GeoJSONBackend).
        Returns:
            GeoDataFrame.
        Raises:
            ValueError: If resultset is not supported.
        """
        if preprocessing_filter is not None:
            raise NotImplementedError("Filtering is not supported for GeoJSONBackend.")
        gdf = gpd.read_file(self.path)
        if resultset == GEOPANDAS:
            return gdf
        else:
            raise ValueError(f"Resultset '{resultset}' not supported by GeoJSONBackend. Supported types: {self.supported_resultset_types}.") 