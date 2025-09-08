"""Indicator registry."""

from __future__ import annotations

import hashlib
import json
import logging
from enum import Enum
from importlib import metadata
from typing import Any, Callable, Dict, List, Optional

from numpy import place
from pydantic import BaseModel

from ghsci.api.models import DataType, IndicatorSchema, LayerSpec, ParameterSchema
from ghsci.spatial.datasources import osmnx_loaders
from ghsci.spatial.storage.backends import StorageBackend
from ghsci.spatial.utils.population import fetch_ghs_pop

from .indicator import Indicator

logger = logging.getLogger(__name__)

# --- INDICATOR REGISTRATION SYSTEM (DEFAULT) ---
_INDICATORS: Dict[str, tuple] = {}


def indicator(
    *,
    id: str,
    name: str,
    description: str,
    input_layers: Dict[str, "LayerSpec"],
    parameters: Dict[str, Any],
    output_type: "DataType",
    output_format: str,
    version: str = "1.0.0",
):
    def _decorator(func: Callable):
        schema = IndicatorSchema(
            id=id,
            name=name,
            description=description,
            input_layers=input_layers,
            parameters=parameters,  # Use parameters directly - no auto-enhancement
            output_type=output_type,
            output_format=output_format,
            version=version,
        )
        _INDICATORS[id] = (schema, func)
        return func

    return _decorator


def get_indicator_schema(indicator_id: str) -> "IndicatorSchema":
    if indicator_id not in _INDICATORS:
        raise Exception(f"Indicator '{indicator_id}' not found in registry.")
    return _INDICATORS[indicator_id][0]


class IndicatorRegistrationError(Exception):
    """Raised when indicator registration fails."""

    def __init__(self, message: str, indicator_id: str = None):
        super().__init__(message)
        self.indicator_id = indicator_id


class IndicatorNotFoundError(Exception):
    """Raised when requested indicator is not found."""

    def __init__(self, message: str, indicator_id: str = None):
        super().__init__(message)
        self.indicator_id = indicator_id


class LayerSourceType(str, Enum):
    FILE = "file"
    DATABASE = "database"
    API = "api"
    SERVICE = "service"
    # Add more as needed (e.g., MEMORY, S3, etc.)


# --- Loader Registry for Hybrid Loader Selection ---
LAYER_LOADER_REGISTRY = {}


def register_layer_loader(
    layer_name, source_type, loader_func, provider=None, loader_name=None
):
    key = (layer_name, source_type, provider, loader_name)
    LAYER_LOADER_REGISTRY[key] = loader_func


def get_layer_loader(layer_name, source_type, provider=None, loader_name=None):
    return LAYER_LOADER_REGISTRY.get((layer_name, source_type, provider, loader_name))


# --- Extend LayerSource for Hybrid Loader Selection ---
class LayerSource(BaseModel):
    """
    Declarative specification for how to load a layer at runtime.
    Supports hybrid loader selection: explicit function, loader name, provider, or fallback.
    """

    source_type: LayerSourceType
    path: Optional[str] = None
    connection: Optional[
        str
    ] = None  # StorageBackend reference (as string for serialization)
    query: Optional[dict] = None
    service_url: Optional[str] = None
    loader_func: Optional[str] = None  # String reference for serialization
    loader_name: Optional[str] = None
    provider: Optional[str] = None
    # Add more fields as needed


# --- LayerLoaderFactory with Hybrid Loader Selection ---
class LayerLoaderFactory:
    """
    Centralized loader for all indicator input layers, using LayerSource and LayerSpec.
    Hybrid loader selection order:
      1. Use loader_func if provided.
      2. Use loader_name if provided (lookup in registry).
      3. Use provider if provided (lookup in registry).
      4. Fallback to registry by (layer name, source type).
      5. Fallback to default logic by DataType.
    """

    def load_layer(self, spec: LayerSpec, source: LayerSource):
        # 1. Explicit function
        if getattr(source, "loader_func", None):
            return source.loader_func(spec, source)
        # 2. Loader name (config/UI-driven)
        if getattr(source, "loader_name", None):
            loader = get_layer_loader(
                spec.name, source.source_type, loader_name=source.loader_name
            )
            if loader:
                return loader(spec, source)
        # 3. Provider
        if getattr(source, "provider", None):
            loader = get_layer_loader(
                spec.name, source.source_type, provider=source.provider
            )
            if loader:
                return loader(spec, source)
        # 4. Registry by (layer name, source type)
        loader = get_layer_loader(spec.name, source.source_type)
        if loader:
            return loader(spec, source)
        # 5. Fallback to default logic
        return self._default_load(spec, source)

    def _default_load(self, spec: LayerSpec, source: LayerSource):
        # Fallback to DataType-based dispatch
        if source.source_type == LayerSourceType.FILE:
            return self._load_file(spec, source)
        elif source.source_type == LayerSourceType.DATABASE:
            return self._load_database(spec, source)
        elif source.source_type == LayerSourceType.API:
            return self._load_api(spec, source)
        elif source.source_type == LayerSourceType.SERVICE:
            return self._load_service(spec, source)
        else:
            raise ValueError(f"Unsupported LayerSourceType: {source.source_type}")

    def _load_file(self, spec: LayerSpec, source: LayerSource):
        # Delegate to datasources loaders based on data type
        # Ensure path is converted to string to avoid DuckDB type errors
        path_str = str(source.path) if source.path else None

        if spec.data_type == DataType.NETWORK:
            # Load NetworkX graph from file
            from pathlib import Path

            import networkx as nx

            path = Path(path_str)
            if path.suffix.lower() == ".graphml":
                return nx.read_graphml(str(path))
            elif path.suffix.lower() == ".gpkg":
                # For GeoPackage files, we need to load as GeoDataFrame first
                # This is a fallback - ideally we'd have a proper NetworkX loader
                raise ValueError(
                    f"NetworkX graphs from {path.suffix} files not yet supported"
                )
            else:
                raise ValueError(
                    f"Unsupported NetworkX graph file format: {path.suffix}"
                )
        elif spec.data_type == DataType.RASTER:
            from ghsci.spatial.datasources.loaders import load_raster

            return load_raster(path_str)
        elif spec.data_type == DataType.VECTOR:
            from ghsci.spatial.datasources.loaders import load_vector

            return load_vector(path_str)
        else:
            raise ValueError(
                f"Unsupported data type for file loading: {spec.data_type}"
            )

    def _load_database(self, spec: LayerSpec, source: LayerSource):
        # TODO: Use StorageBackend for database/cloud loading
        raise NotImplementedError(
            "Database loading not implemented yet. Use StorageBackend abstraction."
        )

    def _load_api(self, spec: LayerSpec, source: LayerSource):
        # TODO: Implement API loading logic or delegate to datasources if available
        raise NotImplementedError("API loading not implemented yet.")

    def _load_service(self, spec: LayerSpec, source: LayerSource):
        place = source.query.get("place") if source.query else None
        network_type = (source.query or {}).get("network_type", "walk")

        # Allow networks to be fetched by place directly (no service_url needed)
        if spec.data_type == DataType.NETWORK:
            if not place:
                raise ValueError("Place is required for service-based network loading")
            from ghsci.spatial.datasources.osmnx_loaders import load_osmnx_graph

            return load_osmnx_graph(place=place, network_type=network_type)

        # Existing population behavior
        if spec.name == "population":
            if place:
                return fetch_ghs_pop(place=place)
            else:
                raise ValueError(
                    "Place is required for service-based population loading"
                )

        # Keep previous service_url hook if you need it:
        if source.service_url and place:
            from ghsci.spatial.datasources import osmnx_loaders

            return osmnx_loaders.load_osmnx_graph(
                place=place, network_type=network_type
            )

        raise NotImplementedError(f"Service loading not implemented for {spec.name}")

    def _validate_layer(self, layer, spec: LayerSpec):
        # TODO: Implement validation logic (CRS, columns, geometry_type, etc.)
        pass
