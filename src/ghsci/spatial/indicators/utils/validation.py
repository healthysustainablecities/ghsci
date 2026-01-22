"""Validation utilities for spatial indicators.

Common validation functions to reduce code duplication and ensure
consistent validation across the codebase.
"""

from __future__ import annotations

import math
import re
from typing import Any

from ..exceptions import QueryCompilationError

# Identifier pattern: valid SQL identifier (alphanumeric and underscore, starting with letter/underscore)
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_identifier(identifier: str, name: str = "identifier") -> None:
    """
    Validate that a string is a valid SQL identifier.

    Args:
        identifier: String to validate
        name: Name of the identifier (for error messages)

    Raises:
        QueryCompilationError: If identifier is invalid
    """
    if not isinstance(identifier, str):
        raise QueryCompilationError(
            f"{name} must be a string, got {type(identifier).__name__}"
        )

    identifier = identifier.strip()
    if not identifier:
        raise QueryCompilationError(f"{name} cannot be empty")

    if not _IDENTIFIER.fullmatch(identifier):
        raise QueryCompilationError(
            f"Invalid {name}: {identifier!r}. "
            f"Must be a valid SQL identifier (alphanumeric and underscore, starting with letter/underscore)"
        )


def validate_bbox(bbox: list[float] | tuple[float, ...], name: str = "bbox") -> None:
    """
    Validate bounding box coordinates.

    Args:
        bbox: Bounding box as [minx, miny, maxx, maxy] or (minx, miny, maxx, maxy)
        name: Name of the bbox parameter (for error messages)

    Raises:
        QueryCompilationError: If bbox is invalid
    """
    if not isinstance(bbox, (list, tuple)):
        raise QueryCompilationError(
            f"{name} must be a list or tuple, got {type(bbox).__name__}"
        )

    if len(bbox) != 4:
        raise QueryCompilationError(
            f"{name} must have exactly 4 elements [minx, miny, maxx, maxy], got {len(bbox)}"
        )

    minx, miny, maxx, maxy = bbox

    # Validate all coordinates are numbers
    if not all(isinstance(c, (int, float)) for c in bbox):
        raise QueryCompilationError(
            f"{name} coordinates must be numbers, got types: {[type(c).__name__ for c in bbox]}"
        )

    # Validate min < max for both axes
    if minx >= maxx:
        raise QueryCompilationError(
            f"Invalid {name}: minx ({minx}) must be < maxx ({maxx})"
        )

    if miny >= maxy:
        raise QueryCompilationError(
            f"Invalid {name}: miny ({miny}) must be < maxy ({maxy})"
        )

    # Validate coordinates are finite (not NaN or Inf)
    # Use math.isfinite() which properly handles NaN, Inf, and -Inf
    if not all(isinstance(c, (int, float)) and math.isfinite(c) for c in bbox):
        raise QueryCompilationError(
            f"{name} coordinates must be finite numbers (not NaN or Inf)"
        )


def validate_result(result: Any) -> Any:
    """
    Validate indicator computation result.

    This function performs basic validation to ensure the result is valid.
    Currently checks that the result is not None. More specific validation
    can be added as needed for different indicator result types.

    Args:
        result: Indicator computation result to validate

    Returns:
        The validated result (unchanged if valid)

    Raises:
        ValueError: If result is invalid
    """
    if result is None:
        raise ValueError("Indicator result cannot be None")

    # Basic validation: result should be a dict, GeoDataFrame, DataArray, or scalar
    # This is a minimal check - more specific validation can be added as needed
    # For now, we allow any non-None result to pass through
    # More specific validation can be added per indicator type if needed

    return result
