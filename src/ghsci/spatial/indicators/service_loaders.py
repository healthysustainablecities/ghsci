"""Service loader registry and implementations for external data services.

This module provides service loaders for fetching data from external services
like OSMnx (networks and features) and GHS-POP (population data).
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from ghsci.api.models import LayerSource, LayerSpec

logger = logging.getLogger(__name__)

# ============================================================================
# SERVICE LOADER REGISTRY
# ============================================================================

# Service loader registry for service-based loaders
SERVICE_LOADER_REGISTRY: dict[str, Callable] = {}


def register_service_loader(service_url: str, loader_func: Callable) -> None:
    """Register a service loader function.

    Args:
        service_url: Service identifier (e.g., "osmnx", "ghspop", "osmnx_features")
        loader_func: Function that takes (spec: LayerSpec, source: LayerSource) and returns data

    Example:
        def load_custom_service(spec, source):
            # Custom service loading logic
            return load_data()

        register_service_loader("custom_service", load_custom_service)
    """
    if service_url in SERVICE_LOADER_REGISTRY:
        logger.warning(f"Overwriting existing service loader for '{service_url}'")
    SERVICE_LOADER_REGISTRY[service_url] = loader_func
    logger.info(f"Registered service loader: {service_url}")


def get_service_loader(service_url: str | None) -> Callable | None:
    """Retrieve a registered service loader function.

    Args:
        service_url: Service identifier

    Returns:
        Loader function if found, None otherwise
    """
    if not service_url:
        return None
    return SERVICE_LOADER_REGISTRY.get(service_url)


def list_service_loaders() -> dict[str, Callable]:
    """Get all registered service loaders.

    Returns:
        Dictionary mapping service_url to loader functions
    """
    return dict(SERVICE_LOADER_REGISTRY)


# ============================================================================
# SERVICE LOADER FUNCTIONS
# ============================================================================


def _dispatch_by_query_params(
    *,
    query: dict[str, Any],
    load_func: Callable[..., Any],
    service_name: str,
    extra_kwargs: dict[str, Any] | None = None,
) -> Any:
    """Dispatch to a loader function using a standard boundary priority.

    Priority: place > geometry > bounds+crs > region

    All other query parameters (besides boundary parameters) are passed through as kwargs.
    """
    extra_kwargs = dict(extra_kwargs or {})

    # Boundary parameters that should NOT be passed as kwargs
    boundary_params = {"place", "geometry", "bounds", "crs", "region"}

    # Extract all non-boundary parameters from query and merge with extra_kwargs
    additional_kwargs = {k: v for k, v in query.items() if k not in boundary_params}
    extra_kwargs.update(additional_kwargs)

    if query.get("place"):
        logger.info(f"[service:{service_name}] Loading using place boundary")
        return load_func(place=query["place"], **extra_kwargs)

    if query.get("geometry"):
        logger.info(f"[service:{service_name}] Loading using geometry boundary")
        return load_func(geometry=query["geometry"], **extra_kwargs)

    if query.get("bounds") and query.get("crs"):
        logger.info(f"[service:{service_name}] Loading using bounds+crs boundary")
        return load_func(bounds=query["bounds"], crs=query["crs"], **extra_kwargs)

    if query.get("region"):
        logger.info(f"[service:{service_name}] Loading using region boundary")
        return load_func(region=query["region"], **extra_kwargs)

    raise ValueError(
        f"{service_name} service requires one of: place, geometry, bounds+crs, or region in query"
    )


def load_osmnx_network_service(spec: LayerSpec, source: LayerSource) -> Any:
    """Load OSMnx network graph from service.

    Args:
        spec: Layer specification
        source: Source configuration with query parameters

    Returns:
        NetworkX graph

    Query parameters:
        - network_type: Network type (default: "walk")
        - place: Place name string
        - geometry: Geometry object
        - bounds: Bounding box tuple (requires crs)
        - crs: CRS string (required with bounds)
        - region: Region object
    """
    from ghsci.spatial.datasources.osmnx_loaders import load_osmnx_graph

    query = source.query or {}
    network_type = query.get("network_type", "walk")
    return _dispatch_by_query_params(
        query=query,
        load_func=load_osmnx_graph,
        service_name="osmnx",
        extra_kwargs={"network_type": network_type},
    )


def load_osmnx_features_service(spec: LayerSpec, source: LayerSource) -> Any:
    """Load OSMnx features from service (POIs, buildings, etc.).

    Args:
        spec: Layer specification
        source: Source configuration with query parameters

    Returns:
        GeoDataFrame with features

    Query parameters:
        - tags: Dictionary of OSM tags to filter (required)
        - place: Place name string
        - geometry: Geometry object
        - bounds: Bounding box tuple (requires crs)
        - crs: CRS string (required with bounds)
        - region: Region object
    """
    from ghsci.spatial.datasources.osmnx_loaders import load_osmnx_features

    query = source.query or {}
    tags = query.get("tags")
    if not tags:
        raise ValueError("OSMnx features service requires 'tags' parameter in query")
    return _dispatch_by_query_params(
        query=query,
        load_func=load_osmnx_features,
        service_name="osmnx_features",
        extra_kwargs={"tags": tags},
    )


def load_overpass_features_service(spec: LayerSpec, source: LayerSource) -> Any:
    """Load Overpass API features from service.

    Args:
        spec: Layer specification
        source: Source configuration with query parameters

    Returns:
        GeoDataFrame with features

    Query parameters:
        - tags: Dictionary of OSM tags to filter (required)
        - element_type: OSM element type - "node", "way", "relation", or "nwr" (default: "nwr")
        - place: Place name string
        - geometry: Geometry object
        - bounds: Bounding box tuple (requires crs)
        - crs: CRS string (required with bounds)
        - region: Region object
        - overpass_url: Custom Overpass API endpoint (optional)
        - timeout: Query timeout in seconds (default: 180)
    """
    from ghsci.spatial.datasources.overpass_loaders import load_overpass_features

    query = source.query or {}
    tags = query.get("tags")
    if not tags:
        raise ValueError("Overpass features service requires 'tags' parameter in query")

    element_type = query.get("element_type", "nwr")
    overpass_url = query.get("overpass_url")
    timeout = query.get("timeout", 180)
    return _dispatch_by_query_params(
        query=query,
        load_func=load_overpass_features,
        service_name="overpass",
        extra_kwargs={
            "tags": tags,
            "element_type": element_type,
            "overpass_url": overpass_url,
            "timeout": timeout,
        },
    )


def load_ghspop_service(spec: LayerSpec, source: LayerSource) -> Any:
    """Load GHS-POP population data from service.

    Args:
        spec: Layer specification
        source: Source configuration with query parameters

    Returns:
        xarray.DataArray with population data

    Query parameters:
        - year: Population year (default: 2020)
        - resolution: Resolution "3ss" or "30ss" (default: "3ss")
        - place: Place name string
        - geometry: Geometry object
        - bounds: Bounding box tuple (requires crs)
        - crs: CRS string (required with bounds)
        - region: Region object
    """
    from ghsci.spatial.utils.population import fetch_ghs_pop

    query = source.query or {}
    year = query.get("year", 2020)
    # Convert year to int if it comes as string from JSON
    if isinstance(year, str):
        year = int(year)
    resolution = query.get("resolution", "3ss")
    return _dispatch_by_query_params(
        query=query,
        load_func=fetch_ghs_pop,
        service_name="ghspop",
        extra_kwargs={"year": year, "resolution": resolution, "crs": query.get("crs")},
    )


# ============================================================================
# REGISTER DEFAULT SERVICE LOADERS
# ============================================================================


def _register_default_service_loaders() -> None:
    """Register default service loaders."""
    register_service_loader("osmnx", load_osmnx_network_service)
    register_service_loader("osmnx_features", load_osmnx_features_service)
    register_service_loader("overpass", load_overpass_features_service)
    register_service_loader("ghspop", load_ghspop_service)


# Initialize default service loaders on module import
_register_default_service_loaders()
