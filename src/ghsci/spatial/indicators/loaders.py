"""Layer loading factory and loader registry for indicator input layers.

This module provides a centralized factory for loading indicator input layers from
various sources (files, databases, services) with support for custom loaders
and path resolution.

Note: This module only loads raw data. CRS transformation and cropping are handled
separately by postprocess_layers() after all layers are loaded.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from ghsci.api.models import DataType, LayerSource, LayerSourceType, LayerSpec
from ghsci.settings.config import BoundsRegion, FileRegion, PlaceRegion

from .connection_pool import DuckDBConnectionPool
from .constants import DEFAULT_CRS, DEFAULT_SCHEMA
from .db_query import compile_structured_select
from .exceptions import LayerLoadError
from .layer_handle import LayerHandle
from .service_loaders import SERVICE_LOADER_REGISTRY, get_service_loader

logger = logging.getLogger(__name__)

# ============================================================================
# LAYER LOADER REGISTRY
# ============================================================================

# Layer loader registry for custom loader functions
LAYER_LOADER_REGISTRY: Dict[tuple, Callable] = {}


def register_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    loader_func: Callable,
    service_url: Optional[str] = None,
) -> None:
    """Register a custom loader function for a specific layer.

    Args:
        layer_name: Name of the layer this loader handles
        source_type: Type of source (file, database, service)
        loader_func: Function to load the layer
        service_url: Optional service_url identifier (e.g., "osmnx", "overpass")

    Example:
        def load_custom_poi(spec, source):
            # Custom loading logic
            import geopandas as gpd
            return gpd.read_file(source.path)

        register_layer_loader("pois", LayerSourceType.FILE, load_custom_poi)
    """
    key = (layer_name, source_type, service_url)
    if key in LAYER_LOADER_REGISTRY:
        logger.warning(f"Overwriting existing loader for {key}")
    LAYER_LOADER_REGISTRY[key] = loader_func


def get_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    service_url: Optional[str] = None,
) -> Optional[Callable]:
    """Retrieve a registered layer loader function.

    Args:
        layer_name: Name of the layer
        source_type: Type of source
        service_url: Optional service_url identifier

    Returns:
        Loader function if found, None otherwise
    """
    return LAYER_LOADER_REGISTRY.get((layer_name, source_type, service_url))


def unregister_layer_loader(
    layer_name: str,
    source_type: LayerSourceType,
    service_url: Optional[str] = None,
) -> None:
    """Unregister a layer loader function.

    Args:
        layer_name: Name of the layer
        source_type: Type of source
        service_url: Optional service_url identifier

    Raises:
        KeyError: If the loader is not registered
    """
    key = (layer_name, source_type, service_url)
    if key not in LAYER_LOADER_REGISTRY:
        raise KeyError(f"Layer loader not found: {key}")
    del LAYER_LOADER_REGISTRY[key]
    logger.info(f"Unregistered layer loader: {key}")


def list_layer_loaders() -> Dict[tuple, Callable]:
    """Get all registered layer loaders.

    Returns:
        Dictionary mapping (layer_name, source_type, service_url) to loader functions
    """
    return dict(LAYER_LOADER_REGISTRY)


def clear_layer_loaders() -> None:
    """Clear all registered layer loaders.

    Useful for testing or reloading loaders.
    """
    LAYER_LOADER_REGISTRY.clear()
    logger.info("Cleared all layer loaders")


# ============================================================================
# LAYER LOADER FACTORY
# ============================================================================


class LayerLoaderFactory:
    """
    Centralized factory for loading indicator input layers from various sources.
    """

    def __init__(self, *, run_context: Optional[Dict[str, Any]] = None):
        # Optional job/run context for resolving project-scoped database connections
        self._run_context = dict(run_context or {})
        # Use singleton connection pool (shared across all factory instances)
        self._connection_pool = DuckDBConnectionPool()

    def load_layer(
        self,
        spec: LayerSpec,
        source: LayerSource,
    ) -> Any:
        """Build a lazy LayerHandle for the specified source configuration.

        The returned LayerHandle defers I/O until the indicator explicitly requests
        a concrete representation (e.g., GeoDataFrame).
        """
        # Cache frequently accessed attributes
        layer_name = spec.name
        source_type = source.source_type

        # 1. Resolve a loader callable (may raise for unimplemented sources)
        service_url = getattr(source, "service_url", None)

        # Try service_url-specific loader (if provided)
        if service_url:
            loader = LAYER_LOADER_REGISTRY.get((layer_name, source_type, service_url))
            if loader:
                return LayerHandle(
                    name=layer_name,
                    spec=spec,
                    source=source,
                    _loader=lambda: loader(spec, source),
                )

        # Try default registry lookup
        loader = LAYER_LOADER_REGISTRY.get((layer_name, source_type, None))
        if loader:
            return LayerHandle(
                name=layer_name,
                spec=spec,
                source=source,
                _loader=lambda: loader(spec, source),
            )

        # 2. Fallback to default logic by data type
        return LayerHandle(
            name=layer_name,
            spec=spec,
            source=source,
            _loader=lambda: self._default_load(spec, source),
        )

    def _default_load(
        self,
        spec: LayerSpec,
        source: LayerSource,
    ) -> Any:
        """Fallback loader dispatch by source type."""
        if source.source_type == LayerSourceType.FILE:
            return self._load_file(spec, source)
        elif source.source_type == LayerSourceType.DATABASE:
            return self._load_database(spec, source)
        elif source.source_type == LayerSourceType.SERVICE:
            return self._load_service(spec, source)
        else:
            raise LayerLoadError(f"Unsupported LayerSourceType: {source.source_type}")

    def _load_file(
        self,
        spec: LayerSpec,
        source: LayerSource,
    ) -> Any:
        """Load layer from file source.

        Returns raw data without CRS transformation or cropping.

        All file types (vector, raster, and network) are loaded through the
        unified loader from datasources.core, which auto-detects format and
        delegates to the appropriate format-specific loader.

        """
        from ghsci.spatial.datasources.core import load

        path = str(source.path) if source.path else None
        if not path:
            raise LayerLoadError("File path is required for file source")

        return load(path)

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
        # Structured-only: compile query into parameterized SQL, run against project DB.
        # Connection resolution:
        # - connection can be an absolute path to a .duckdb file
        # - or "duckdb://project" to mean the project DB for this run_context
        if not source.connection:
            raise LayerLoadError("DATABASE LayerSource requires 'connection'")

        conn_str = str(source.connection)
        db_path: Optional[str] = None
        default_schema = DEFAULT_SCHEMA

        if conn_str.startswith("duckdb://project"):
            # Resolve to per-project DB using run_context (no global active project state).
            project_name = str(self._run_context.get("project_name") or "").strip()
            if not project_name:
                raise LayerLoadError(
                    "DATABASE connection 'duckdb://project' requires run_context.project_name"
                )
            from ghsci.settings.loader import get_projects_root

            db_path = str(
                Path(get_projects_root()) / project_name / "db" / "project.duckdb"
            )
        else:
            db_path = conn_str

        query = source.query or {}

        # Use connection pool instead of creating new connection
        conn = self._connection_pool.get_connection(db_path, read_only=True)

        # Pass connection to compile_structured_select for CRS validation
        compiled = compile_structured_select(
            query,
            default_schema=default_schema,
            connection=conn,  # Enable CRS validation
        )

        # Execute query using pooled connection (no need to close - pool manages lifecycle)
        import geopandas as gpd
        import pandas as pd

        df = conn.execute(compiled.sql, compiled.params).fetchdf()

        # Convert to GeoDataFrame for vector layers when a geometry column is present.
        if spec.data_type == DataType.VECTOR:
            from .constants import DEFAULT_GEOMETRY_COLUMN

            geom_col = compiled.geometry_column or DEFAULT_GEOMETRY_COLUMN
            if geom_col in df.columns:
                try:
                    import shapely.wkb

                    df = df.copy()
                    df[geom_col] = df[geom_col].apply(
                        lambda x: shapely.wkb.loads(bytes(x)) if x is not None else None
                    )
                    return gpd.GeoDataFrame(df, geometry=geom_col, crs=DEFAULT_CRS)
                except Exception as e:
                    # Log error and raise exception - silent failures break downstream code expecting GeoDataFrame
                    from .exceptions import GeometryConversionError

                    logger.error(
                        f"Failed to convert geometry column '{geom_col}' to GeoDataFrame "
                        f"for layer {spec.name}: {type(e).__name__}: {e}"
                    )
                    raise GeometryConversionError(
                        f"Cannot convert database query result to GeoDataFrame: geometry column "
                        f"'{geom_col}' conversion failed. Original error: {e}"
                    ) from e
        return df

    def _load_service(
        self,
        spec: LayerSpec,
        source: LayerSource,
    ) -> Any:
        """Load data from external services via registered service loaders.

        Returns raw data without CRS transformation or cropping.

        Args:
            spec: Layer specification
            source: Source configuration with service_url and query parameters

        Raises:
            ValueError: If service_url is missing
            NotImplementedError: If service_url is not registered
        """
        if not source.service_url:
            raise LayerLoadError(
                f"service_url is required for service source (layer: {spec.name})"
            )

        loader = get_service_loader(source.service_url)
        if not loader:
            available = list(SERVICE_LOADER_REGISTRY.keys())
            raise NotImplementedError(
                f"Service '{source.service_url}' not found for layer '{spec.name}'. "
                f"Available services: {available}"
            )

        logger.info(f"Loading {spec.name} from service '{source.service_url}'")
        return loader(spec, source)
