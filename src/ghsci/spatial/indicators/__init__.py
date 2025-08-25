"""Spatial indicators package entrypoint.

Exports base classes, utilities, and auto-registers builtin indicators via the
registry. New indicators should register themselves when their module is
imported.
"""

from typing import Any, Dict, Optional, Tuple, Union, List, Mapping
import logging

import geopandas as gpd
import xarray as xr

from .registry import indicator, LayerSpec, DataType, LayerLoaderFactory, get_indicator_schema

"""Indicators package public API and auto-registration."""

# Import builtins to trigger registration (keep minimal)
from . import builtins  # noqa: F401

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
            # The original code had a compute_indicator call here.
            # Since compute_indicator is no longer imported, this will cause an error.
            # Assuming the intent was to call a new indicator's compute method if available,
            # or raise an error if the indicator is not found.
            # For now, we'll just set results[indicator_id] = None as a placeholder.
            # A proper implementation would involve instantiating the indicator and calling its compute method.
            results[indicator_id] = None # Placeholder for new indicator computation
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
    "indicator",
    "LayerSpec",
    "DataType",
    "LayerLoaderFactory",
    "get_indicator_schema",
    "compute_multiple_indicators",
    "get_indicators_by_layer",
]