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


def get_mvt_module() -> Optional[Any]:
    """Get the mapbox_vector_tile module if available.

    Returns:
        The mvt module if available, None otherwise

    Raises:
        RuntimeError: If MVT functionality is required but not available
    """
    if not MVT_AVAILABLE:
        return None
    return mvt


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


def get_dependency_info() -> dict:
    """Get information about available dependencies.

    Returns:
        Dictionary with dependency availability status
    """
    info = {
        "mapbox_vector_tile": {
            "available": MVT_AVAILABLE,
            "module": mvt.__name__ if MVT_AVAILABLE and mvt else None,
        },
        "pyogrio": {
            "available": PYOGRIO_AVAILABLE,
            "module": pyogrio.__name__ if PYOGRIO_AVAILABLE and pyogrio else None,
        },
    }

    # Add version information if available
    if MVT_AVAILABLE:
        try:
            from importlib.metadata import version

            info["mapbox_vector_tile"]["version"] = version("mapbox-vector-tile")
        except Exception:
            info["mapbox_vector_tile"]["version"] = "unknown"

    if PYOGRIO_AVAILABLE:
        try:
            from importlib.metadata import version

            info["pyogrio"]["version"] = version("pyogrio")
        except Exception:
            info["pyogrio"]["version"] = "unknown"

    return info


# Convenience exports for backward compatibility
__all__ = [
    "mvt",
    "pyogrio",
    "MVT_AVAILABLE",
    "PYOGRIO_AVAILABLE",
    "get_mvt_module",
    "require_mvt",
    "get_pyogrio_module",
    "get_dependency_info",
]
