"""Exceptions for the indicator system."""

from __future__ import annotations


class IndicatorNotFoundError(Exception):
    """Raised when requested indicator is not found."""

    def __init__(self, message: str, indicator_id: str | None = None):
        super().__init__(message)
        self.indicator_id = indicator_id


class LayerLoadError(Exception):
    """Base exception for layer loading errors."""

    pass


class GeometryConversionError(LayerLoadError):
    """Raised when conversion to GeoDataFrame fails."""

    pass


class LayerRegistrationError(Exception):
    """Raised when layer registration in DuckDB fails."""

    pass


class QueryCompilationError(Exception):
    """Raised when query compilation fails due to invalid parameters."""

    pass


class ConnectionError(Exception):
    """Raised when DuckDB connection operations fail.

    Note: This is a domain-specific exception. The built-in ConnectionError
    is for network-related errors. This exception is for DuckDB connection
    management issues.
    """

    pass
