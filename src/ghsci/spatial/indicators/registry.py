"""Indicator registry and layer loading system.

This module provides a comprehensive system for registering spatial indicators and
loading their input layers from various sources.

Key Components:
    1. Indicator Registration System:
       - Decorator-based registration (@indicator)
       - Schema validation and management
       - Version tracking
       - Custom error types for better error handling

    2. Layer Loading Factory:
       - Multi-source support (file, database, API, service)
       - Extensible loader registry
       - Automatic CRS normalization
       - Boundary-based cropping
       - Project-relative path resolution

    3. Hybrid Loader Selection:
       - Priority-based loader selection
       - Custom loader functions
       - Provider-specific loaders
       - Named loaders from registry
       - Fallback to default loaders

Extensibility:
    - Register custom loaders: `register_layer_loader()`
    - Register custom indicators: `@indicator` decorator
    - Override default loading behavior per layer
    - Plugin-style architecture for new data sources

Example Usage:
    # Register a custom indicator
    @indicator(
        id="my_custom_indicator",
        name="Custom Analysis",
        description="Performs custom spatial analysis",
        input_layers={"network": network_spec, "pois": poi_spec},
        parameters={"threshold": param_spec},
        output_type=DataType.VECTOR,
        output_format="gpkg"
    )
    def calculate_custom_indicator(layers, params):
        # Implementation
        return result

    # Register a custom loader
    def load_custom_data(spec, source):
        # Custom loading logic
        return data

    register_layer_loader(
        layer_name="custom_layer",
        source_type=LayerSourceType.FILE,
        loader_func=load_custom_data
    )

    # Use the factory to load layers
    factory = LayerLoaderFactory()
    source = LayerSource(source_type=LayerSourceType.FILE, path="data.gpkg")
    layer = factory.load_layer(spec, source, target_crs="EPSG:4326")

Architecture:
    The module follows a plugin-style architecture where:
    - Indicators are self-registering via decorators
    - Loaders are registered in a global registry
    - The factory mediates between specs, sources, and loaders
    - Each component can be extended independently
"""

from __future__ import annotations

import logging
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import geopandas as gpd
from pydantic import BaseModel

from ghsci.api.models import DataType, IndicatorSchema, LayerSpec
from ghsci.settings.config import BoundsRegion, FileRegion, PlaceRegion

from .indicator import Indicator

logger = logging.getLogger(__name__)

# ============================================================================
# CONSTANTS
# ============================================================================

# Supported network file formats
NETWORK_FILE_FORMATS = {
    ".graphml": "GraphML (OSMnx native format)",
    ".gpkg": "GeoPackage (edges + nodes tables)",
    ".parquet": "GeoParquet (edges as GeoDataFrame)",
}

# Default crop mode for boundary operations
DEFAULT_CROP_MODE = "auto"

# Default CRS for fallback operations
DEFAULT_CRS = "EPSG:4326"

# ============================================================================
# INDICATOR REGISTRATION SYSTEM
# ============================================================================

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
) -> Callable:
    """Decorator to register an indicator function with its schema.

    Args:
        id: Unique identifier for the indicator
        name: Human-readable name
        description: Description of what the indicator calculates
        input_layers: Dictionary of required input layers
        parameters: Dictionary of configurable parameters
        output_type: Type of output data (raster, vector, etc.)
        output_format: Format of the output file
        version: Version of the indicator (default: "1.0.0")

    Returns:
        Decorator function that registers the indicator

    Example:
        @indicator(
            id="my_indicator",
            name="My Custom Indicator",
            description="Calculates something interesting",
            input_layers={"layer1": LayerSpec(...)},
            parameters={"param1": ParameterSchema(...)},
            output_type=DataType.RASTER,
            output_format="tif"
        )
        def calculate_my_indicator(layers, params):
            # Implementation
            pass
    """

    def _decorator(func: Callable) -> Callable:
        if id in _INDICATORS:
            logger.warning(
                f"Indicator '{id}' is being re-registered. Previous registration will be overwritten."
            )

        schema = IndicatorSchema(
            id=id,
            name=name,
            description=description,
            input_layers=input_layers,
            parameters=parameters,
            output_type=output_type,
            output_format=output_format,
            version=version,
        )
        _INDICATORS[id] = (schema, func)
        return func

    return _decorator


def get_indicator_schema(indicator_id: str) -> "IndicatorSchema":
    """Retrieve the schema for a registered indicator.

    Args:
        indicator_id: The unique identifier of the indicator

    Returns:
        IndicatorSchema for the requested indicator

    Raises:
        IndicatorNotFoundError: If the indicator is not registered
    """
    if indicator_id not in _INDICATORS:
        raise IndicatorNotFoundError(
            f"Indicator '{indicator_id}' not found in registry. "
            f"Available indicators: {', '.join(_INDICATORS.keys())}",
            indicator_id=indicator_id,
        )
    return _INDICATORS[indicator_id][0]


def list_indicators() -> Dict[str, "IndicatorSchema"]:
    """Get all registered indicators.

    Returns:
        Dictionary mapping indicator IDs to their schemas
    """
    return {id: schema for id, (schema, _) in _INDICATORS.items()}


def get_indicator_function(indicator_id: str) -> Callable:
    """Retrieve the implementation function for a registered indicator.

    Args:
        indicator_id: The unique identifier of the indicator

    Returns:
        The indicator's implementation function

    Raises:
        IndicatorNotFoundError: If the indicator is not registered
    """
    if indicator_id not in _INDICATORS:
        raise IndicatorNotFoundError(
            f"Indicator '{indicator_id}' not found in registry. "
            f"Available indicators: {', '.join(_INDICATORS.keys())}",
            indicator_id=indicator_id,
        )
    return _INDICATORS[indicator_id][1]


def unregister_indicator(indicator_id: str) -> None:
    """Remove an indicator from the registry.

    Useful for testing or dynamic plugin systems.

    Args:
        indicator_id: The unique identifier of the indicator to remove

    Raises:
        IndicatorNotFoundError: If the indicator is not registered
    """
    if indicator_id not in _INDICATORS:
        raise IndicatorNotFoundError(
            f"Cannot unregister indicator '{indicator_id}': not found in registry",
            indicator_id=indicator_id,
        )
    del _INDICATORS[indicator_id]
    logger.info(f"Unregistered indicator: {indicator_id}")


def clear_indicators() -> None:
    """Clear all registered indicators.

    Useful for testing or reloading indicators.
    """
    _INDICATORS.clear()
    logger.info("Cleared all registered indicators")


class IndicatorRegistrationError(Exception):
    """Raised when indicator registration fails."""

    def __init__(self, message: str, indicator_id: Optional[str] = None):
        super().__init__(message)
        self.indicator_id = indicator_id


class IndicatorNotFoundError(Exception):
    """Raised when requested indicator is not found."""

    def __init__(self, message: str, indicator_id: Optional[str] = None):
        super().__init__(message)
        self.indicator_id = indicator_id


# ============================================================================
# LAYER SOURCE TYPES AND LOADER REGISTRY
# ============================================================================


class LayerSourceType(str, Enum):
    """Supported source types for loading layers."""

    FILE = "file"
    DATABASE = "database"
    API = "api"
    SERVICE = "service"
    # Add more as needed (e.g., MEMORY, S3, etc.)


# Layer loader registry for custom loader functions
LAYER_LOADER_REGISTRY: Dict[tuple, Callable] = {}


def register_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    loader_func: Callable,
    provider: Optional[str] = None,
    loader_name: Optional[str] = None,
) -> None:
    """Register a custom loader function for a specific layer.

    Args:
        layer_name: Name of the layer this loader handles
        source_type: Type of source (file, database, api, service)
        loader_func: Function to load the layer
        provider: Optional provider identifier (e.g., "osm", "ghs")
        loader_name: Optional loader name for UI/config selection

    Example:
        def load_custom_poi(spec, source):
            # Custom loading logic
            return gpd.read_file(source.path)

        register_layer_loader("pois", LayerSourceType.FILE, load_custom_poi)
    """
    key = (layer_name, source_type, provider, loader_name)
    if key in LAYER_LOADER_REGISTRY:
        logger.warning(f"Overwriting existing loader for {key}")
    LAYER_LOADER_REGISTRY[key] = loader_func


def get_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    provider: Optional[str] = None,
    loader_name: Optional[str] = None,
) -> Optional[Callable]:
    """Retrieve a registered layer loader function.

    Args:
        layer_name: Name of the layer
        source_type: Type of source
        provider: Optional provider identifier
        loader_name: Optional loader name

    Returns:
        Loader function if found, None otherwise
    """
    return LAYER_LOADER_REGISTRY.get((layer_name, source_type, provider, loader_name))


def unregister_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    provider: Optional[str] = None,
    loader_name: Optional[str] = None,
) -> None:
    """Unregister a layer loader function.

    Args:
        layer_name: Name of the layer
        source_type: Type of source
        provider: Optional provider identifier
        loader_name: Optional loader name

    Raises:
        KeyError: If the loader is not registered
    """
    key = (layer_name, source_type, provider, loader_name)
    if key not in LAYER_LOADER_REGISTRY:
        raise KeyError(f"Layer loader not found: {key}")
    del LAYER_LOADER_REGISTRY[key]
    logger.info(f"Unregistered layer loader: {key}")


def list_layer_loaders() -> Dict[tuple, Callable]:
    """Get all registered layer loaders.

    Returns:
        Dictionary mapping (layer_name, source_type, provider, loader_name) to loader functions
    """
    return dict(LAYER_LOADER_REGISTRY)


def clear_layer_loaders() -> None:
    """Clear all registered layer loaders.

    Useful for testing or reloading loaders.
    """
    LAYER_LOADER_REGISTRY.clear()
    logger.info("Cleared all layer loaders")


# ============================================================================
# LAYER SOURCE AND LOADER FACTORY
# ============================================================================


class LayerSource(BaseModel):
    """Declarative specification for how to load a layer at runtime.

    Supports multiple loading strategies with a flexible priority system:
    - Explicit loader function
    - Named loader from registry
    - Provider-specific loader
    - Default loaders by data type

    Attributes:
        source_type: Type of data source (file, database, api, service)
        path: File path for file-based sources
        connection: Database/backend connection string
        query: Query parameters (e.g., place name, SQL query, API params)
        service_url: URL for service-based sources
        loader_func: String reference to custom loader function
        loader_name: Named loader identifier for registry lookup
        provider: Provider identifier (e.g., "osm", "ghs", "custom")
    """

    source_type: LayerSourceType
    path: Optional[str] = None
    connection: Optional[str] = None  # StorageBackend reference
    query: Optional[dict] = None
    service_url: Optional[str] = None
    loader_func: Optional[str] = None  # String reference for serialization
    loader_name: Optional[str] = None
    provider: Optional[str] = None


class LayerLoaderFactory:
    """Centralized factory for loading indicator input layers.

    This factory implements a flexible, extensible loading system with support for:
    - Multiple data sources (files, databases, APIs, services)
    - Custom loaders via registry
    - Automatic CRS normalization
    - Boundary-based cropping
    - Path resolution (project-relative and absolute)

    Loader Selection Priority:
        1. Explicit loader_func if provided
        2. loader_name lookup in registry
        3. provider-specific loader
        4. Default loader by (layer_name, source_type)
        5. Fallback to built-in loaders by DataType

    Example:
        factory = LayerLoaderFactory()

        # Load from file
        source = LayerSource(source_type=LayerSourceType.FILE, path="data/pois.gpkg")
        layer = factory.load_layer(spec, source, target_crs="EPSG:4326")

        # Load from service
        source = LayerSource(
            source_type=LayerSourceType.SERVICE,
            query={"place": "Turin, Italy", "network_type": "walk"}
        )
        network = factory.load_layer(network_spec, source)
    """

    def load_layer(
        self,
        spec: LayerSpec,
        source: LayerSource,
        *,
        target_crs: Optional[str] = None,
        boundary_geom: Optional[Any] = None,
        boundary_crs: Optional[str] = None,
        crop_mode: str = "auto",
    ) -> Any:
        """Load a layer using the specified source configuration.

        This method implements a flexible loader selection strategy, trying multiple
        options in priority order until a suitable loader is found.

        Args:
            spec: Layer specification (name, data type, etc.)
            source: Source configuration (type, path, query, etc.)
            target_crs: Optional CRS to normalize the layer to
            boundary_geom: Optional boundary geometry for cropping
            boundary_crs: CRS of the boundary geometry
            crop_mode: Cropping strategy ("auto", "clip", "mask", etc.)

        Returns:
            Loaded layer data (GeoDataFrame, raster, NetworkX graph, etc.)

        Raises:
            ValueError: If no suitable loader is found
        """
        # 1. Explicit function (highest priority)
        if getattr(source, "loader_func", None):
            return source.loader_func(spec, source)

        # 2. Loader name (config/UI-driven)
        if getattr(source, "loader_name", None):
            loader = get_layer_loader(
                spec.name, source.source_type, loader_name=source.loader_name
            )
            if loader:
                return loader(spec, source)

        # 3. Provider-specific loader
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

        # 5. Fallback to default logic by data type
        return self._default_load(
            spec,
            source,
            target_crs=target_crs,
            boundary_geom=boundary_geom,
            boundary_crs=boundary_crs,
            crop_mode=crop_mode,
        )

    def _default_load(
        self,
        spec: LayerSpec,
        source: LayerSource,
        *,
        target_crs: Optional[str] = None,
        boundary_geom: Optional[Any] = None,
        boundary_crs: Optional[str] = None,
        crop_mode: str = "auto",
    ) -> Any:
        # Fallback to DataType-based dispatch
        if source.source_type == LayerSourceType.FILE:
            return self._load_file(
                spec,
                source,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )
        elif source.source_type == LayerSourceType.DATABASE:
            return self._load_database(spec, source)
        elif source.source_type == LayerSourceType.API:
            return self._load_api(spec, source)
        elif source.source_type == LayerSourceType.SERVICE:
            return self._load_service(
                spec,
                source,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )
        else:
            raise ValueError(f"Unsupported LayerSourceType: {source.source_type}")

    def _normalize_layer_crs(self, data: Any, layer_name: str) -> Any:
        """Normalize any supported data object to the project CRS.

        This function is tolerant to errors and will return the input data unchanged
        if normalization fails for any reason.
        """
        try:
            from ghsci.settings import settings as _settings
            from ghsci.spatial.utils.crs_validation import _normalize_layer_crs as _nlc

            target = _settings.user.crs
            return _nlc(data, target, layer_name)
        except Exception as e:
            logger.warning(f"CRS normalization failed for layer '{layer_name}': {e}")
            return data

    def _postprocess(
        self,
        data: Any,
        layer_name: str,
        *,
        target_crs: Optional[str],
        boundary_geom: Optional[Any],
        boundary_crs: Optional[str],
        crop_mode: str,
    ) -> Any:
        """Apply CRS normalization and boundary cropping in a single, reusable step."""
        # Normalize CRS if requested
        if target_crs:
            data = self._normalize_layer_crs(data, layer_name)

        # Crop if boundary provided
        if boundary_geom is not None and boundary_crs is not None:
            from ghsci.spatial.utils.crop import crop_layer_to_boundary

            # Don't catch ValueError - let validation errors propagate
            # They indicate data/region mismatch and must fail the job
            data = crop_layer_to_boundary(
                data, boundary_geom, boundary_crs, mode=crop_mode, strict=True
            )

        return data

    def _resolve_project_path(self, path_str: str) -> str:
        """Centralized path resolution for all project files.

        Args:
            path_str: Relative or absolute path to resolve

        Returns:
            Resolved absolute path
        """
        from ghsci.settings.loader import (
            get_active_project,
            get_active_project_name,
            get_projects_root,
        )

        path = Path(path_str)

        # If absolute path, return as-is
        if path.is_absolute():
            return str(path)

        # Resolve relative paths to project directory
        active_project = get_active_project()
        if active_project:
            project_name = get_active_project_name()
            if project_name:
                projects_root = get_projects_root()
                project_dir = projects_root / project_name
                return str(project_dir / path)

        # Fallback to original path if no project context
        return path_str

    def _load_file(
        self,
        spec: LayerSpec,
        source: LayerSource,
        *,
        target_crs: Optional[str] = None,
        boundary_geom: Optional[Any] = None,
        boundary_crs: Optional[str] = None,
        crop_mode: str = "auto",
    ) -> Any:
        # Delegate to datasources loaders based on data type
        # Ensure path is converted to string to avoid DuckDB type errors
        path_str = str(source.path) if source.path else None

        # Use centralized path resolution
        if path_str:
            path_str = self._resolve_project_path(path_str)

        if spec.data_type == DataType.NETWORK:
            return self._load_network_file(
                path_str,
                spec.name,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )
        elif spec.data_type == DataType.RASTER:
            from ghsci.spatial.datasources.loaders import load_raster

            data = load_raster(path_str)
            return self._postprocess(
                data,
                spec.name,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )
        elif spec.data_type == DataType.VECTOR:
            from ghsci.spatial.datasources.loaders import load_vector

            data = load_vector(path_str)
            return self._postprocess(
                data,
                spec.name,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )
        else:
            raise ValueError(
                f"Unsupported data type for file loading: {spec.data_type}"
            )

    def _load_database(self, spec: LayerSpec, source: LayerSource) -> Any:
        """Load data from database source.

        Args:
            spec: Layer specification
            source: Source configuration with database connection details

        Returns:
            Loaded layer data

        Raises:
            NotImplementedError: Database loading not yet implemented
        """
        # TODO: Use StorageBackend for database/cloud loading
        raise NotImplementedError(
            "Database loading not implemented yet. Use StorageBackend abstraction."
        )

    def _load_api(self, spec: LayerSpec, source: LayerSource) -> Any:
        """Load data from API source.

        Args:
            spec: Layer specification
            source: Source configuration with API details

        Returns:
            Loaded layer data

        Raises:
            NotImplementedError: API loading not yet implemented
        """
        # TODO: Implement API loading logic or delegate to datasources if available
        raise NotImplementedError("API loading not implemented yet.")

    def _load_service(
        self,
        spec: LayerSpec,
        source: LayerSource,
        *,
        target_crs: Optional[str] = None,
        boundary_geom: Optional[Any] = None,
        boundary_crs: Optional[str] = None,
        crop_mode: str = "auto",
    ) -> Any:
        """Load data from external services (OSMnx, GHS-POP, etc.)."""
        if spec.data_type == DataType.NETWORK:
            return self._load_network_service(
                spec,
                source,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )

        # Population service loading
        if spec.name == "population":
            from ghsci.spatial.utils.population import fetch_ghs_pop

            place = source.query.get("place") if source.query else None
            if not place:
                raise ValueError(
                    "Place is required for service-based population loading"
                )

            data = fetch_ghs_pop(place=place)
            return self._postprocess(
                data,
                spec.name,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )

        raise NotImplementedError(f"Service loading not implemented for {spec.name}")

    def _load_network_service(
        self,
        spec: LayerSpec,
        source: LayerSource,
        *,
        target_crs: Optional[str] = None,
        boundary_geom: Optional[Any] = None,
        boundary_crs: Optional[str] = None,
        crop_mode: str = "auto",
    ) -> Any:
        """Load network from OSMnx service using place, geometry, or bounds.

        Priority order:
        1. Explicit parameters in source.query (place, geometry, bounds)
        2. Region configuration from settings

        This method delegates to load_osmnx_graph which already handles
        all boundary types through normalize_boundary_to_wgs84().
        """
        from ghsci.settings import settings
        from ghsci.spatial.datasources.osmnx_loaders import load_osmnx_graph

        query = source.query or {}
        # Get network_type from query (frontend override) or settings (config default)
        network_type = query.get("network_type") or settings.user.network.network_type

        # Diagnostics: report active project and region as read from project config.yaml
        try:
            import yaml  # type: ignore

            from ghsci.settings.loader import get_active_project_name, get_projects_root

            active_project = get_active_project_name()
            if active_project:
                projects_root = get_projects_root()
                config_path = projects_root / active_project / "config.yaml"
                logger.info(
                    f"[network-service] Active project='{active_project}', config='{config_path}'"
                )
                if config_path.exists():
                    with open(config_path, "r") as f:
                        _cfg = yaml.safe_load(f) or {}
                        _region = _cfg.get("region", {})
                        logger.info(
                            f"[network-service] Project region (from config): type={_region.get('type')}, "
                            f"name={_region.get('name') or _region.get('place')}, file={_region.get('file')}, bounds={_region.get('bounds')}"
                        )
        except Exception as _diag_err:
            logger.debug(
                f"[network-service] Could not read project config for diagnostics: {_diag_err}"
            )

        # Helper to avoid repeating postprocess calls
        def _load_and_postprocess(data: Any) -> Any:
            return self._postprocess(
                data,
                spec.name,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )

        # Option 1: Explicit boundary parameters in query (highest priority)
        # These come from the frontend or API caller
        if query.get("place"):
            logger.info(
                f"[network-service] Using query.place='{query['place']}' with network_type='{network_type}'"
            )
            data = load_osmnx_graph(place=query["place"], network_type=network_type)
            # Diagnostics: log node/edge counts immediately after load
            try:
                import networkx as nx  # type: ignore

                if isinstance(data, nx.Graph):
                    logger.info(
                        f"[network-service] Loaded graph (query.place): nodes={data.number_of_nodes()}, edges={data.number_of_edges()}"
                    )
            except Exception:
                pass
            return _load_and_postprocess(data)

        if query.get("geometry"):
            logger.info(
                f"[network-service] Using query.geometry with network_type='{network_type}'"
            )
            data = load_osmnx_graph(
                geometry=query["geometry"], network_type=network_type
            )
            try:
                import networkx as nx  # type: ignore

                if isinstance(data, nx.Graph):
                    logger.info(
                        f"[network-service] Loaded graph (query.geometry): nodes={data.number_of_nodes()}, edges={data.number_of_edges()}"
                    )
            except Exception:
                pass
            return _load_and_postprocess(data)

        if query.get("bounds") and query.get("crs"):
            logger.info(
                f"[network-service] Using query.bounds+crs with network_type='{network_type}'"
            )
            data = load_osmnx_graph(
                bounds=query["bounds"], crs=query["crs"], network_type=network_type
            )
            try:
                import networkx as nx  # type: ignore

                if isinstance(data, nx.Graph):
                    logger.info(
                        f"[network-service] Loaded graph (query.bounds): nodes={data.number_of_nodes()}, edges={data.number_of_edges()}"
                    )
            except Exception:
                pass
            return _load_and_postprocess(data)

        # Option 2: Fall back to region from settings
        # This allows running indicators without explicitly passing region each time
        region_config = settings.user.region

        if isinstance(region_config, PlaceRegion):
            logger.info(
                f"[network-service] Using settings.user.region (place='{region_config.place}') with network_type='{network_type}'"
            )
            data = load_osmnx_graph(
                place=region_config.place, network_type=network_type
            )
            try:
                import networkx as nx  # type: ignore

                if isinstance(data, nx.Graph):
                    logger.info(
                        f"[network-service] Loaded graph (settings.place): nodes={data.number_of_nodes()}, edges={data.number_of_edges()}"
                    )
            except Exception:
                pass
            return _load_and_postprocess(data)

        elif isinstance(region_config, FileRegion):
            # Load region file and extract geometry
            region_gdf = self._load_region_file(region_config.file)
            geometry = (
                region_gdf.unary_union
            )  # Combine all geometries into single polygon
            crs = str(region_gdf.crs) if region_gdf.crs else DEFAULT_CRS
            logger.info(
                f"[network-service] Using settings.user.region file='{region_config.file}' (crs={crs}) with network_type='{network_type}'"
            )
            data = load_osmnx_graph(
                geometry=geometry, crs=crs, network_type=network_type
            )
            try:
                import networkx as nx  # type: ignore

                if isinstance(data, nx.Graph):
                    logger.info(
                        f"[network-service] Loaded graph (settings.file geometry): nodes={data.number_of_nodes()}, edges={data.number_of_edges()}"
                    )
            except Exception:
                pass
            return _load_and_postprocess(data)

        elif isinstance(region_config, BoundsRegion):
            logger.info(
                f"[network-service] Using settings.user.region bounds={tuple(region_config.bounds)} (crs={region_config.crs}) with network_type='{network_type}'"
            )
            data = load_osmnx_graph(
                bounds=tuple(region_config.bounds),
                crs=region_config.crs,
                network_type=network_type,
            )
            try:
                import networkx as nx  # type: ignore

                if isinstance(data, nx.Graph):
                    logger.info(
                        f"[network-service] Loaded graph (settings.bounds): nodes={data.number_of_nodes()}, edges={data.number_of_edges()}"
                    )
            except Exception:
                pass
            return _load_and_postprocess(data)

        raise ValueError(
            "Network loading requires region configuration with place, file, or bounds. "
            "Please configure region in config.yaml or pass boundary parameters in query."
        )

    def _load_region_file(self, file_path: str) -> gpd.GeoDataFrame:
        """Load region boundary file (GeoJSON, GeoPackage, Shapefile, etc.).

        Args:
            file_path: Path to region file (absolute or relative to project dir)

        Returns:
            GeoDataFrame containing region boundary geometries

        Raises:
            FileNotFoundError: If the region file doesn't exist
        """
        # Use centralized path resolution
        resolved_path = self._resolve_project_path(file_path)
        path = Path(resolved_path)

        if not path.exists():
            raise FileNotFoundError(
                f"Region file not found: {path}. "
                f"Please check the 'region.file' path in config.yaml"
            )

        return gpd.read_file(str(path))

    def _load_network_file(
        self,
        path_str: str,
        layer_name: str,
        *,
        target_crs: Optional[str] = None,
        boundary_geom: Optional[Any] = None,
        boundary_crs: Optional[str] = None,
        crop_mode: str = "auto",
    ) -> Any:
        """Load NetworkX graph from file.

        Supports multiple formats:
        - GraphML (.graphml): OSMnx native format
        - GeoPackage (.gpkg): TODO - edges + nodes tables
        - GeoParquet (.parquet): TODO - edges as GeoDataFrame

        Args:
            path_str: Path to network file
            layer_name: Name of the layer (for logging)
            target_crs: Optional CRS to normalize to
            boundary_geom: Optional boundary geometry for cropping
            boundary_crs: CRS of the boundary geometry
            crop_mode: Cropping strategy

        Returns:
            NetworkX graph

        Raises:
            ValueError: If file format is not supported
        """
        import networkx as nx

        path = Path(path_str)
        file_ext = path.suffix.lower()

        if file_ext == ".graphml":
            G = nx.read_graphml(str(path))
            return self._postprocess(
                G,
                layer_name,
                target_crs=target_crs,
                boundary_geom=boundary_geom,
                boundary_crs=boundary_crs,
                crop_mode=crop_mode,
            )
        elif file_ext in [".gpkg", ".parquet"]:
            # Future enhancement: Support these formats
            format_desc = NETWORK_FILE_FORMATS.get(file_ext, file_ext)
            raise NotImplementedError(
                f"Loading NetworkX graphs from {format_desc} files is not yet implemented. "
                f"Currently supported: {', '.join(NETWORK_FILE_FORMATS.keys())}"
            )
        else:
            supported = ", ".join(NETWORK_FILE_FORMATS.keys())
            raise ValueError(
                f"Unsupported network file format: {file_ext}. "
                f"Supported formats: {supported}"
            )

    def _validate_layer(self, layer: Any, spec: LayerSpec) -> None:
        """Validate loaded layer against spec requirements.

        Args:
            layer: Loaded layer data
            spec: Layer specification with requirements

        TODO: Implement validation logic:
        - CRS validation
        - Required columns check
        - Geometry type validation
        - Data quality checks
        """
        pass
