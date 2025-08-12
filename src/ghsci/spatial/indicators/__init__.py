"""Spatial indicators package entrypoint.

Exports base classes, utilities, and auto-registers builtin indicators via the
registry. New indicators should register themselves when their module is
imported.
"""

from typing import Any, Dict, Optional, Tuple, Union, List, Mapping
import logging

import geopandas as gpd
import xarray as xr

from .indicator import Indicator, VectorIndicator, RasterIndicator
from .spatial_units import (
    create_vector_units,
    create_raster_units,
    create_grid_units,
    create_h3_units,
    raster_to_vector_units,
)

from .compute import compute_indicator

# Expose registry APIs
from .registry import (
    register_indicator,
    list_indicators,
    get_indicator,
    get_indicator_schema,
    instantiate_indicator,
    parameters_hash,
    discover_indicators,
    indicator,
    export_catalog_schema,
    # New additions
    clear_registry,
    is_registered,
    unregister_indicator,

    get_registry_stats,

    IndicatorMetadata,
)

"""Indicators package public API and auto-registration."""

# Import builtins to trigger registration (keep minimal)
from . import builtins  # noqa: F401
discover_indicators()

# Convenience functions
def compute_multiple_indicators(
    indicator_ids: List[str],
    layers: Dict[str, Any],
    overrides: Optional[Dict[str, Mapping[str, object]]] = None
) -> Dict[str, Union[gpd.GeoDataFrame, xr.DataArray]]:
    """Compute multiple indicators with shared layers.
    
    Args:
        indicator_ids: List of indicator IDs to compute
        layers: Shared input layers
        overrides: Per-indicator parameter overrides
        
    Returns:
        Dictionary mapping indicator IDs to their results
    """
    results = {}
    overrides = overrides or {}
    
    for indicator_id in indicator_ids:
        try:
            indicator_overrides = overrides.get(indicator_id, {})
            result = compute_indicator(indicator_id, layers, **indicator_overrides)
            results[indicator_id] = result
        except Exception as e:
            logger.error(f"Failed to compute indicator {indicator_id}: {e}")
            results[indicator_id] = None
    
    return results


def get_indicators_by_layer(layer_name: str) -> List[str]:
    """Get all indicators that use a specific layer.
    
    Args:
        layer_name: Name of the layer
        
    Returns:
        List of indicator IDs that require or use the layer
    """
    from .registry import _INDICATORS
    
    matching_indicators = []
    
    for indicator in _INDICATORS.values():
        if layer_name in indicator.metadata.layers:
            matching_indicators.append(indicator.metadata.id)
    
    return matching_indicators


__all__ = [
    "Indicator",
    "VectorIndicator",
    "RasterIndicator",
    "create_vector_units",
    "create_raster_units",
    "create_grid_units",
    "create_h3_units",
    "raster_to_vector_units",
    # Registry
    "register_indicator",

    "list_indicators",
    "get_indicator",
    "get_indicator_schema",
    "instantiate_indicator",
    "parameters_hash",
    "discover_indicators",
    "indicator",
    "export_catalog_schema",
    "compute_indicator",
    # Utils

    # New additions
    "clear_registry",
    "is_registered", 
    "unregister_indicator",

    "get_registry_stats",
    "compute_multiple_indicators",
    "get_indicators_by_layer",
]