"""FastAPI router for vector tile endpoints.

This module provides REST API endpoints for:
- Vector tile generation and serving
- GeoJSON data extraction
- Dataset bounds calculation
- Column filtering and spatial queries
- Caching and performance optimization
"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from ghsci.api.models import DatasetMetadata

from .helpers import handle_service_error, resolve_crs_parameter, should_bypass_cache
from .service import vector_tile_service
from .utils import resolve_and_validate_path

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/vectors")


@router.get("/tiles/{z}/{x}/{y}.mvt")
async def get_mvt_tile(
    request: Request,
    z: int,
    x: int,
    y: int,
    path: str = Query(
        ..., description="Absolute or project-relative file path to a vector dataset"
    ),
    layer: Optional[str] = Query(
        None, description="Layer name in the MVT (defaults to 'layer')"
    ),
    crs: str = Query(
        "EPSG:4326", description="CRS used for bbox filtering; encoding is WGS84"
    ),
    no_cache: bool = Query(
        False,
        description="Bypass server cache and HTTP caching (also honored via request headers)",
    ),
):
    """Get MVT tile data from vector dataset."""
    try:
        bypass = should_bypass_cache(request, no_cache)

        tile_data, headers = await vector_tile_service.get_mapbox_vector_tile_async(
            zoom=z,
            tile_x=x,
            tile_y=y,
            path=path,
            layer=layer,
            crs=crs,
            if_none_match=request.headers.get("if-none-match"),
            no_cache=bypass,
        )

        return Response(content=tile_data, headers=headers)

    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "get MVT tile", z=z, x=x, y=y, path=path)


@router.get("/geojson")
async def get_geojson(
    request: Request,
    path: str = Query(
        ...,
        description="Absolute or project-relative file path to a vector dataset (GPKG/GeoJSON/Parquet)",
    ),
    west: Optional[float] = Query(None, ge=-180, le=180),
    south: Optional[float] = Query(None, ge=-90, le=90),
    east: Optional[float] = Query(None, ge=-180, le=180),
    north: Optional[float] = Query(None, ge=-90, le=90),
    crs: str = Query("EPSG:4326", description="Output CRS for GeoJSON (default WGS84)"),
    target_crs: Optional[str] = Query(
        None, description="Deprecated alias for 'crs'", deprecated=True
    ),
    limit: Optional[int] = Query(
        50000, ge=1, le=200000, description="Max features to return"
    ),
    no_cache: bool = Query(
        False, description="Bypass server/cache and suppress 304 responses"
    ),
):
    """Get GeoJSON data from vector dataset."""
    try:
        output_crs = resolve_crs_parameter(crs, target_crs)
        bypass = should_bypass_cache(request, no_cache)

        geojson_data, headers = await vector_tile_service.get_geojson_async(
            path=path,
            west=west,
            south=south,
            east=east,
            north=north,
            crs=output_crs,
            limit=limit,
            if_none_match=request.headers.get("if-none-match"),
            no_cache=bypass,
        )

        return JSONResponse(content=geojson_data, headers=headers)

    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "read vector data", path=path)


@router.get("/metadata", response_model=DatasetMetadata)
async def get_vector_metadata(
    request: Request,
    path: str = Query(
        ...,
        description="Absolute or project-relative file path to a vector dataset (Parquet)",
    ),
):
    """
    Get basic metadata for vector layer (parallel to tiles/metadata).

    Returns metadata with bounds in the source CRS from the GeoParquet file.
    The CRS is extracted from the GeoParquet metadata (defaults to EPSG:4326 if not found).

    Returns:
    - bounds: {west, south, east, north} (in source CRS from GeoParquet)
    - info: {feature_count, geometry_types, attributes, crs, statistics}
    - crs: string (from GeoParquet file metadata)

    """
    try:
        metadata_data = await vector_tile_service.get_metadata(path=path)
        print(f"[DEBUG] Metadata for path={path}: {metadata_data}")

        return JSONResponse(content=metadata_data)

    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "read metadata", path=path)
