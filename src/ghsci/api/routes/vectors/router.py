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

# Legacy cache module removed; using CacheManager instead
from ghsci.api.caching import CacheManager, MemoryBackend
from ghsci.api.models import DatasetMetadata
from ghsci.settings import settings

from .cache_analysis import analysis_cache
from .data_analysis import data_analyzer
from .dependencies import MVT_AVAILABLE, get_dependency_info, require_mvt
from .helpers import (
    create_error_response,
    handle_service_error,
    parse_keep_parameter,
    resolve_crs_parameter,
)
from .models import (
    BoundsRequest,
    BoundsResponse,
    GeoJSONRequest,
    StatsRequest,
    StatsResponse,
    VectorTileRequest,
)
from .service import vector_tile_service
from .validation import validate_vector_file

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/vectors")
_vector_cache = CacheManager(
    backends=[
        MemoryBackend(
            max_size=getattr(settings.core, "vector_tile_cache_size", 1000),
            max_age_seconds=getattr(settings.core, "vector_tile_cache_age", 300),
        )
    ],
    name="vectors",
)


@router.get("/tiles/_selfcheck")
async def tiles_selfcheck():
    """Runtime check to verify MVT encoder availability."""
    try:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as pkg_version

        from shapely.geometry import LineString

        if not MVT_AVAILABLE:
            return JSONResponse(
                content={"ok": False, "error": "mapbox_vector_tile not available"},
                status_code=503,
            )

        # Quick encode test
        mvt = require_mvt()
        features = [{"geometry": LineString([(0, 0), (1, 1)]), "properties": {"id": 1}}]
        layer_spec = {"name": "layer", "features": features}
        tile = mvt.encode(
            layer_spec,
            default_options={"quantize_bounds": (-1, -1, 2, 2), "extents": 256},
        )

        # Get version info from dependency manager
        dep_info = get_dependency_info()
        mod_version = dep_info["mapbox_vector_tile"].get("version", "unknown")

        return JSONResponse(
            content={
                "ok": True,
                "module": "mapbox_vector_tile",
                "module_version": mod_version,
            }
        )

    except Exception as e:
        logger.exception("Tiles selfcheck failed")
        return JSONResponse(content={"ok": False, "error": str(e)}, status_code=500)


@router.post("/_cache_clear")
async def cache_clear():
    """Clear the tile cache (useful for testing and debugging)."""
    # Use consolidated cache manager going forward. clear_cache() may be removed if no longer used.
    cleared = _vector_cache.clear()
    return JSONResponse(
        content={
            "message": "Cache cleared successfully",
            "cleared_entries": cleared,
            "remaining_entries": 0,
        }
    )


@router.get("/_cache/stats")
async def get_vector_cache_stats():
    """Return lightweight cache metrics for vector endpoints."""
    return JSONResponse(content=_vector_cache.stats())


@router.get("/tiles/{z}/{x}/{y}.mvt/compare")
async def compare_mvt_tile_sizes(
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
):
    """Compare tile sizes with and without column filtering."""
    try:
        # Get tile with all columns (no keep parameter)
        tile_all, _ = await vector_tile_service.get_mapbox_vector_tile_async(
            zoom=z,
            tile_x=x,
            tile_y=y,
            path=path,
            layer=layer,
            crs=crs,
            attributes_to_keep=None,
        )

        # Get tile with only osmid and length
        tile_filtered, _ = await vector_tile_service.get_mapbox_vector_tile_async(
            zoom=z,
            tile_x=x,
            tile_y=y,
            path=path,
            layer=layer,
            crs=crs,
            attributes_to_keep=["osmid", "length"],
        )

        size_all_kb = len(tile_all) / 1024
        size_filtered_kb = len(tile_filtered) / 1024
        savings_kb = size_all_kb - size_filtered_kb
        savings_percent = (savings_kb / size_all_kb * 100) if size_all_kb > 0 else 0

        return JSONResponse(
            content={
                "tile_coordinates": {"z": z, "x": x, "y": y},
                "comparison": {
                    "all_columns": {
                        "size_kb": round(size_all_kb, 2),
                        "size_bytes": len(tile_all),
                    },
                    "filtered_columns": {
                        "size_kb": round(size_filtered_kb, 2),
                        "size_bytes": len(tile_filtered),
                        "columns": ["osmid", "length"],
                    },
                    "savings": {
                        "kb": round(savings_kb, 2),
                        "percent": round(savings_percent, 1),
                    },
                },
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "compare MVT tile sizes", z=z, x=x, y=y, path=path)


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
    keep: Optional[str] = Query(
        None, description="Comma-separated list of attribute names to keep"
    ),
):
    """Get MVT tile data from vector dataset."""
    try:
        keep_list = parse_keep_parameter(keep)

        tile_data, headers = await vector_tile_service.get_mapbox_vector_tile_async(
            zoom=z,
            tile_x=x,
            tile_y=y,
            path=path,
            layer=layer,
            crs=crs,
            attributes_to_keep=keep_list,
            if_none_match=request.headers.get("if-none-match"),
        )

        return Response(content=tile_data, headers=headers)

    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "get MVT tile", z=z, x=x, y=y, path=path)


@router.get("/tiles/{z}/{x}/{y}.mvt/debug")
async def debug_mvt_tile(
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
    keep: Optional[str] = Query(
        None, description="Comma-separated list of attribute names to keep"
    ),
):
    """Debug endpoint to inspect MVT tile contents and verify column filtering."""
    try:
        keep_list = parse_keep_parameter(keep)

        tile_data, headers = await vector_tile_service.get_mapbox_vector_tile_async(
            zoom=z,
            tile_x=x,
            tile_y=y,
            path=path,
            layer=layer,
            crs=crs,
            attributes_to_keep=keep_list,
            if_none_match=request.headers.get("if-none-match"),
        )

        # Decode tile to inspect contents
        try:
            mvt = require_mvt()
            decoded = mvt.decode(tile_data)

            debug_info = {
                "tile_coordinates": {"z": z, "x": x, "y": y},
                "tile_size_bytes": len(tile_data),
                "tile_size_kb": round(len(tile_data) / 1024, 2),
                "layers": {},
            }

            for layer_name, layer_data in decoded.items():
                features = layer_data.get("features", [])
                if features:
                    sample_feature = features[0]
                    properties = sample_feature.get("properties", {})
                    debug_info["layers"][layer_name] = {
                        "feature_count": len(features),
                        "sample_properties": list(properties.keys()),
                        "property_count": len(properties),
                    }

            return JSONResponse(content=debug_info, headers=headers)

        except Exception as decode_error:
            return create_error_response(f"Failed to decode tile: {decode_error}", 500)

    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "debug MVT tile", z=z, x=x, y=y, path=path)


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
    keep: Optional[str] = Query(
        None, description="Comma-separated list of attribute names to keep"
    ),
):
    """Get GeoJSON data from vector dataset."""
    try:
        output_crs = resolve_crs_parameter(crs, target_crs)
        keep_list = parse_keep_parameter(keep)

        geojson_data, headers = await vector_tile_service.get_geojson_async(
            path=path,
            west=west,
            south=south,
            east=east,
            north=north,
            crs=output_crs,
            limit=limit,
            attributes_to_keep=keep_list,
            if_none_match=request.headers.get("if-none-match"),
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
        description="Absolute or project-relative file path to a vector dataset (GPKG/GeoJSON/Parquet)",
    ),
    crs: str = Query("EPSG:4326", description="Output CRS for bounds"),
    target_crs: Optional[str] = Query(
        None, description="Deprecated alias for 'crs'", deprecated=True
    ),
):
    """
    Get basic metadata for vector layer (parallel to tiles/metadata).

    Returns:
    - bounds: {west, south, east, north}
    - info: {feature_count, geometry_types, attributes, crs, statistics}
    - crs: string

    Note: For advanced classification (quantiles, breaks), use /vectors/stats
    """
    try:
        output_crs = resolve_crs_parameter(crs, target_crs)

        metadata_data, headers = await vector_tile_service.get_metadata_async(
            path=path,
            crs=output_crs,
            if_none_match=request.headers.get("if-none-match"),
        )

        return JSONResponse(content=metadata_data, headers=headers)

    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "read metadata", path=path)


@router.get("/validate")
async def validate_vector(
    path: str = Query(
        ...,
        description="Absolute or project-relative file path to a vector dataset (GPKG/GeoJSON/Parquet/Shapefile)",
    ),
    expect: str = Query("any", description="Expected geometry: 'any' or 'polygon'"),
):
    """Validate a vector dataset and return lightweight metadata.

    Reuses existing readers and path validation logic. Returns a small JSON
    payload suitable for client-side validation flows.
    """
    try:
        if expect not in {"any", "polygon"}:
            raise HTTPException(status_code=400, detail="Invalid expect parameter")

        result = validate_vector_file(path, expect=expect)
        return JSONResponse(content=result)
    except HTTPException:
        raise
    except Exception as e:
        handle_service_error(e, "validate vector dataset", path=path)


@router.get("/stats", response_model=StatsResponse)
async def get_vector_stats(
    request: Request,
    path: str = Query(
        ...,
        description="Absolute or project-relative file path to a vector dataset (GPKG/GeoJSON/Parquet)",
    ),
    attribute: str = Query(
        ...,
        description="Attribute name to analyze for styling",
    ),
    method: str = Query(
        "quantiles",
        description="Analysis method: 'quantiles' (default) or 'equal-interval'",
    ),
    sample_size: int = Query(
        10000,
        ge=100,
        le=100000,
        description="Maximum number of features to sample for analysis (default: 10000)",
    ),
):
    """
    Analyze vector data attribute for data-driven styling.

    This endpoint analyzes a specific attribute in vector data and returns:
    - Basic statistics (min, max, mean, median, std)
    - Data characteristics (numeric vs categorical)

    The frontend uses this data to generate appropriate styling.
    The analysis is cached for performance and can be extended with additional
    methods and validation in future versions.
    """
    try:
        logger.info(
            f"Analyzing attribute '{attribute}' in {path} using method '{method}'"
        )

        # Analyze the data
        result = await data_analyzer.analyze_attribute(
            path=path, attribute=attribute, method=method, sample_size=sample_size
        )

        # Convert to response model
        response = StatsResponse(**result)

        logger.info(
            f"Analysis complete: {response.count} values, range {response.min:.2f}-{response.max:.2f}"
        )
        return response

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Stats analysis failed for {path}:{attribute}: {e}")
        handle_service_error(e, "analyze vector data", path=path, attribute=attribute)


@router.get("/stats/cache")
async def get_analysis_cache_stats():
    """
    Get cache statistics for data analysis.

    Returns information about cached analysis results including:
    - Total number of entries
    - Active (non-expired) entries
    - Expired entries
    - Cache configuration
    """
    try:
        stats = analysis_cache.stats()
        return JSONResponse(content=stats)
    except Exception as e:
        logger.error(f"Failed to get cache stats: {e}")
        return JSONResponse(
            content={"error": "Failed to get cache statistics"}, status_code=500
        )


@router.post("/stats/cache/clear")
async def clear_analysis_cache():
    """
    Clear all cached analysis results.

    This is useful for testing and debugging, or when you want to force
    fresh analysis of all datasets.
    """
    try:
        cleared_count = analysis_cache.clear()
        return JSONResponse(
            content={
                "message": "Analysis cache cleared successfully",
                "cleared_entries": cleared_count,
            }
        )
    except Exception as e:
        logger.error(f"Failed to clear cache: {e}")
        return JSONResponse(content={"error": "Failed to clear cache"}, status_code=500)
