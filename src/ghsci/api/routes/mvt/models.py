"""Pydantic models for MVT API endpoints.

Adapted from fast-geoparquet-features models for local filesystem usage.
"""

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class OutputFormat(str, Enum):
    """Supported output formats for features endpoint."""

    GEOJSON = "geojson"
    GEOJSONSEQ = "geojsonseq"
    CSV = "csv"
    PARQUET = "parquet"


class FeaturesRequest(BaseModel):
    """Request model for features endpoint."""

    path: str = Field(..., description="Local filesystem path to Parquet file")
    bbox: Optional[str] = Field(
        None, description="Bounding box as 'west,south,east,north'"
    )
    filter: Optional[str] = Field(None, description="CQL2-Text filter expression")
    f: OutputFormat = Field(OutputFormat.GEOJSON, description="Output format")
    limit: int = Field(10000, ge=1, le=100000, description="Maximum features to return")
    offset: int = Field(0, ge=0, description="Pagination offset")


class Bounds(BaseModel):
    """Bounding box model."""

    west: float
    south: float
    east: float
    north: float


class MetadataResponse(BaseModel):
    """Response model for metadata endpoint."""

    bounds: Bounds
    crs: str = Field(..., description="Coordinate reference system")
    feature_count: Optional[int] = Field(None, description="Total number of features")
    geometry_types: Optional[List[str]] = Field(
        None, description="Geometry types present"
    )
    attributes: Optional[List[str]] = Field(
        None, description="Available attribute columns"
    )


class HealthResponse(BaseModel):
    """Response model for health check endpoint."""

    status: str = Field(..., description="Service status")
    duckdb_available: bool = Field(..., description="DuckDB availability")
    spatial_extension: bool = Field(..., description="Spatial extension loaded")
    version: Optional[str] = Field(None, description="DuckDB version")


class TileRequest(BaseModel):
    """Request model for tile endpoint (query parameters)."""

    path: str = Field(..., description="Local filesystem path to Parquet file")
    layer: str = Field("layer", description="MVT layer name")
    filter: Optional[str] = Field(None, description="CQL2-Text filter expression")
