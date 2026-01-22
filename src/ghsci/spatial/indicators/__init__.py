"""Spatial indicators package entrypoint.

Exports registry functions and optional utilities. Auto-registers builtin indicators
via the registry. New indicators should register themselves when their module is
imported.

The registry pattern is the primary approach for indicator computation.
Utilities (caching, validation) are optional and can be used independently.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping

logger = logging.getLogger(__name__)


from ghsci.api.models import DataType, LayerSpec

# Import builtins to trigger registration (keep minimal)
from . import builtins  # noqa: F401
from .loaders import LayerLoaderFactory
from .registry import get_indicator_schema, indicator, list_indicators
from .utils import validate_result


# Convenience functions
def compute_multiple_indicators(
    indicator_ids: list[str],
    layers: dict[str, Any],
    overrides: dict[str, Mapping[str, object]] | None = None,
) -> dict[str, Any]:
    """Compute multiple indicators honoring declared prerequisites."""
    from .registry import compute_indicators_with_dependencies

    try:
        return compute_indicators_with_dependencies(indicator_ids, layers, overrides)
    except Exception as e:
        logger.error(f"Failed to compute indicators {indicator_ids}: {e}")
        raise


def get_indicators_by_layer(layer_name: str) -> list[str]:
    """Get all indicators that use a specific layer.

    Args:
        layer_name: Name of the layer

    Returns:
        List of indicator IDs that require or use the layer
    """
    matching: list[str] = []
    for indicator_id, schema in list_indicators().items():
        input_layers = schema.input_layers or {}
        if layer_name in input_layers:
            matching.append(indicator_id)
    return matching


__all__ = [
    # Registry (core)
    "indicator",
    "LayerSpec",
    "DataType",
    "LayerLoaderFactory",
    "get_indicator_schema",
    # Convenience functions
    "compute_multiple_indicators",
    "get_indicators_by_layer",
    # Optional utilities
    "validate_result",
]
