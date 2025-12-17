"""Centralized dependency management for vector tile processing.

This module handles optional dependencies and provides a single source of truth
for import availability across the vector tile API. This eliminates inconsistent
import patterns and makes dependency management more maintainable.
"""

import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

# Mapbox Vector Tile support
try:
    import mapbox_vector_tile as mvt

    MVT_AVAILABLE = True
    logger.debug("mapbox_vector_tile imported successfully")
except ImportError as e:
    mvt = None
    MVT_AVAILABLE = False
    logger.debug(f"mapbox_vector_tile not available: {e}")

# PyOGRIO support for optimized OGR operations
try:
    import pyogrio

    PYOGRIO_AVAILABLE = True
    logger.debug("pyogrio imported successfully")
except ImportError as e:
    pyogrio = None
    PYOGRIO_AVAILABLE = False
    logger.debug(f"pyogrio not available: {e}")


def require_mvt() -> Any:
    """Require mapbox_vector_tile module, raising error if not available.

    Returns:
        The mvt module

    Raises:
        RuntimeError: If mapbox_vector_tile is not available
    """
    if not MVT_AVAILABLE:
        raise RuntimeError(
            "mapbox_vector_tile is required for this operation but not available. "
            "Install with: pip install mapbox-vector-tile"
        )
    return mvt


def get_pyogrio_module() -> Optional[Any]:
    """Get the pyogrio module if available.

    Returns:
        The pyogrio module if available, None otherwise
    """
    if not PYOGRIO_AVAILABLE:
        return None
    return pyogrio


# Convenience exports
__all__ = [
    "require_mvt",
    "get_pyogrio_module",
]
