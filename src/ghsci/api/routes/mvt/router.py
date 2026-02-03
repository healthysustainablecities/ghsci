"""FastAPI router for MVT endpoints.

Adapted from fast-geoparquet-features for local filesystem usage.
Provides MapLibre-compatible vector tile and features APIs.
"""

import logging
from typing import Annotated, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .models import FeaturesRequest, HealthResponse, OutputFormat
from .service import mvt_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/mvt")


@router.get("/tiles/{z}/{x}/{y}.mvt")
async def get_vector_tile(
    z: int,
    x: int,
    y: int,
    path: str = Query(..., description="Local filesystem path to Parquet file"),
    layer: str = Query("layer", description="MVT layer name"),
    filter: Optional[str] = Query(None, description="CQL2-Text filter expression"),
):
    """Get Mapbox Vector Tile.

    URL pattern designed for MapLibre compatibility:
    /api/v1/mvt/tiles/{z}/{x}/{y}.mvt?path=/path/to/file.parquet

    Args:
        z: Zoom level
        x: Tile X coordinate
        y: Tile Y coordinate
        path: Path to Parquet file
        layer: MVT layer name (default: "layer")
        filter: Optional CQL2-Text filter
    """
    try:
        tile_data = await mvt_service.get_vector_tile(z, x, y, path, layer, filter)

        return Response(
            content=tile_data,
            media_type="application/vnd.mapbox-vector-tile",
            headers={
                "Content-Type": "application/vnd.mapbox-vector-tile",
                "X-Layer": layer,
            },
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Tile endpoint error: {e}")
        raise HTTPException(status_code=500, detail=f"Tile generation failed: {str(e)}")


@router.get("/features")
async def get_features(request: Annotated[FeaturesRequest, Query()]):
    """Get features from Parquet file with optional filtering.

    Supports bbox filtering, CQL2-Text expressions, and multiple output formats.
    """
    try:
        data, headers = await mvt_service.get_features(
            path=request.path,
            bbox=request.bbox,
            filter_expr=request.filter,
            limit=request.limit,
            offset=request.offset,
            output_format=request.f.value,
        )

        # Handle streaming responses (GeoJSONSeq)
        if isinstance(data, StreamingResponse):
            return data

        # Handle regular responses
        response_kwargs = {"content": data}
        if headers:
            response_kwargs["headers"] = headers

        if request.f == OutputFormat.GEOJSON:
            return JSONResponse(**response_kwargs)
        elif request.f == OutputFormat.CSV:
            return Response(media_type="text/csv", **response_kwargs)
        elif request.f == OutputFormat.PARQUET:
            return Response(
                media_type="application/vnd.apache.parquet", **response_kwargs
            )
        else:
            return Response(**response_kwargs)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Features endpoint error: {e}")
        raise HTTPException(status_code=500, detail=f"Feature query failed: {str(e)}")


@router.get("/metadata")
async def get_metadata(
    path: str = Query(..., description="Local filesystem path to Parquet file")
):
    """Get metadata for Parquet file.

    Returns bounds, feature count, geometry types, and attributes.
    Used by MapLibre for map bounds fitting.
    """
    try:
        metadata = await mvt_service.get_metadata(path)
        return JSONResponse(content=metadata)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Metadata endpoint error: {e}")
        raise HTTPException(
            status_code=500, detail=f"Metadata extraction failed: {str(e)}"
        )


@router.get("/health", response_model=HealthResponse)
async def health_check():
    """Health check for DuckDB spatial extension."""
    try:
        # Test DuckDB availability
        conn = mvt_service.get_duckdb_connection()

        # Test spatial extension
        result = conn.execute(
            "SELECT ST_Area(ST_GeomFromText('POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))'))"
        ).fetchone()
        spatial_loaded = result is not None

        # Get version
        version_result = conn.execute("SELECT version()").fetchone()
        version = version_result[0] if version_result else None

        return HealthResponse(
            status="healthy" if spatial_loaded else "degraded",
            duckdb_available=True,
            spatial_extension=spatial_loaded,
            version=version,
        )

    except Exception as e:
        logger.error(f"Health check failed: {e}")
        return HealthResponse(
            status="unhealthy", duckdb_available=False, spatial_extension=False
        )
