from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from typing import Optional
from pathlib import Path
import geopandas as gpd
from shapely.geometry import box
import numpy as np
import json

router = APIRouter(prefix="/vectors")


def _read_vector(path: str) -> gpd.GeoDataFrame:
    p = Path(path)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"Vector file not found: {path}")
    # Use driver autodetection; gpd.read_file handles GPKG/GeoJSON/Shapefile, and for Parquet use read_parquet
    if p.suffix.lower() == ".parquet":
        return gpd.read_parquet(p)
    return gpd.read_file(p)


@router.get("/geojson")
def get_geojson(
    path: str = Query(..., description="Absolute or project-relative file path to a vector dataset (GPKG/GeoJSON/Parquet)"),
    west: Optional[float] = Query(None),
    south: Optional[float] = Query(None),
    east: Optional[float] = Query(None),
    north: Optional[float] = Query(None),
    target_crs: str = Query("EPSG:4326", description="Output CRS for GeoJSON (default WGS84)"),
    limit: Optional[int] = Query(50000, ge=1, le=200000, description="Max features to return"),
):
    try:
        gdf = _read_vector(path)
        if gdf.empty:
            return {"type": "FeatureCollection", "features": []}

        if gdf.crs is None:
            # Assume WGS84 if missing
            gdf.set_crs("EPSG:4326", inplace=True, allow_override=True)

        # Reproject to compute bbox filter in source CRS safely
        if all(v is not None for v in (west, south, east, north)):
            # Build bbox in requested output CRS, then transform back to source to filter efficiently
            bbox_out = gpd.GeoSeries([box(west, south, east, north)], crs=target_crs)
            bbox_src = bbox_out.to_crs(gdf.crs)
            gdf = gdf[gdf.intersects(bbox_src.iloc[0])]

        # Reproject to target CRS for GeoJSON
        if str(gdf.crs) != target_crs:
            gdf = gdf.to_crs(target_crs)

        # Optional limit
        if limit is not None and len(gdf) > limit:
            gdf = gdf.iloc[:limit].copy()

        # Sanitize non-finite values and nulls for JSON compliance
        try:
            # Replace +/-inf with NaN, then output NaN as null in GeoJSON
            for col in gdf.columns:
                if gdf[col].dtype.kind in ("f",):
                    gdf[col] = gdf[col].replace([np.inf, -np.inf], np.nan)
            # Drop rows with empty geometries
            gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.notnull()]
        except Exception:
            pass

        geojson_str = gdf.to_json(na='null')
        return JSONResponse(content=json.loads(geojson_str))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read vector: {e}")


@router.get("/bounds")
def get_bounds(
    path: str = Query(..., description="Absolute or project-relative file path to a vector dataset (GPKG/GeoJSON/Parquet)"),
    target_crs: str = Query("EPSG:4326", description="Output CRS for bounds"),
):
    try:
        gdf = _read_vector(path)
        if gdf.empty:
            return {"west": None, "south": None, "east": None, "north": None}
        if gdf.crs is None:
            gdf.set_crs("EPSG:4326", inplace=True, allow_override=True)
        if str(gdf.crs) != target_crs:
            gdf = gdf.to_crs(target_crs)
        minx, miny, maxx, maxy = gdf.total_bounds
        # Guard against non-finite
        vals = [minx, miny, maxx, maxy]
        vals = [None if (v is None or (isinstance(v, float) and not np.isfinite(v))) else float(v) for v in vals]
        return {"west": vals[0], "south": vals[1], "east": vals[2], "north": vals[3]}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read bounds: {e}")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read vector: {e}")
