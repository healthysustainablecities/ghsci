"""Data readers for various vector formats.

This module provides functions for reading vector data from different formats:
- GeoParquet files with spatial filtering
- GeoJSON, GPKG, and other OGR-supported formats
- Column selection and spatial bbox filtering
- CRS transformation and bounds calculation
"""

import json
import logging
from pathlib import Path
from typing import List, Optional, Tuple, cast

import fiona
import geopandas as gpd
import pyarrow.parquet as pq
from fastapi import HTTPException
from pyproj import Transformer
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shp_transform

from .dependencies import get_pyogrio_module
from .utils import resolve_and_validate_path

logger = logging.getLogger(__name__)


def _get_source_crs(path: Path) -> str:
    """Get source CRS string from vector file."""
    try:
        with fiona.open(str(path)) as src:
            src_crs = src.crs_wkt or src.crs
        return src_crs if src_crs is not None else "EPSG:4326"
    except Exception:
        return "EPSG:4326"


def _transform_bounds_to_crs(
    bounds: Tuple[float, float, float, float], src_crs: str, target_crs: str
) -> Tuple[float, float, float, float]:
    """Transform bounding box from source CRS to target CRS."""
    minx, miny, maxx, maxy = bounds
    geom = box(minx, miny, maxx, maxy)
    to_target = Transformer.from_crs(src_crs, target_crs, always_xy=True).transform
    geom_out = shp_transform(to_target, geom)
    return geom_out.bounds


def _get_geodataframe_bounding_box(
    gdf: gpd.GeoDataFrame, target_crs: str
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Get bounds of GeoDataFrame in target CRS."""
    if gdf.empty:
        return (None, None, None, None)

    if gdf.crs is None:
        gdf.set_crs("EPSG:4326", inplace=True, allow_override=True)

    if str(gdf.crs) != target_crs:
        gdf = gdf.to_crs(target_crs)

    bounds = gdf.total_bounds
    return (float(bounds[0]), float(bounds[1]), float(bounds[2]), float(bounds[3]))


def _filter_dataframe_columns(
    gdf: gpd.GeoDataFrame, columns: Optional[List[str]]
) -> gpd.GeoDataFrame:
    """Filter GeoDataFrame to specified columns, always including geometry."""
    if not columns:
        return gdf

    existing_cols = [col for col in columns if col in gdf.columns]
    if not existing_cols:
        return gdf

    geom_col = str(gdf.geometry.name)
    if geom_col not in existing_cols:
        existing_cols.append(geom_col)

    return gdf[existing_cols]


def _log_missing_dataframe_columns(
    path: str, requested: List[str], available: List[str]
) -> None:
    """Log warning for missing columns."""
    missing_cols = [col for col in requested if col not in available]
    if missing_cols:
        logger.warning(
            f"Requested columns not found in {path}: {missing_cols}. Available columns: {available}"
        )


def read_vector(path: str, columns: Optional[List[str]] = None) -> gpd.GeoDataFrame:
    """Read vector data from various formats."""
    resolved = resolve_and_validate_path(path)

    if resolved.suffix.lower() == ".parquet":
        gdf = _read_parquet_geodataframe(resolved, columns)
    else:
        gdf = gpd.read_file(resolved)
        gdf = _filter_dataframe_columns(gdf, columns)

    # Basic sanity: ensure geometry column exists
    if gdf.empty or gdf.geometry.name not in gdf.columns:
        return gdf

    return gdf


def _read_parquet_geodataframe(
    path: Path, columns: Optional[List[str]] = None
) -> gpd.GeoDataFrame:
    """Read Parquet vector data with column filtering."""
    if not columns:
        return gpd.read_parquet(path)

    geom_col, src_crs, all_cols = get_parquet_geo_info(path)
    _log_missing_dataframe_columns(str(path), columns, all_cols)

    existing_cols = [col for col in columns if col in all_cols]
    if not existing_cols:
        return gpd.read_parquet(path, columns=[geom_col] if geom_col else None)

    if geom_col and geom_col not in existing_cols:
        existing_cols.append(geom_col)

    return gpd.read_parquet(path, columns=existing_cols)


def get_parquet_geo_info(path: Path) -> Tuple[Optional[str], Optional[str], List[str]]:
    """Extract GeoParquet metadata: (geometry column name, CRS string, column names)."""
    try:
        pf = pq.ParquetFile(str(path))
        # Get column names from Arrow schema
        cols = (
            list(pf.schema_arrow.names)
            if getattr(pf, "schema_arrow", None) is not None
            else list(pf.schema.names)
        )
        meta = (
            pf.schema_arrow.metadata
            if getattr(pf, "schema_arrow", None) is not None
            else pf.schema.metadata
        )
        geom_col: Optional[str] = None
        crs_str: Optional[str] = None
        if meta and b"geo" in meta:
            try:
                geo = json.loads(meta[b"geo"].decode("utf-8"))
                geom_col = (
                    geo.get("primary_column")
                    or geo.get("primary_geometry")
                    or "geometry"
                )
                col_meta = geo.get("columns", {}).get(geom_col, {})
                crs_str = col_meta.get("crs") or col_meta.get("crs_wkt") or None
            except Exception:
                pass
        return (geom_col, crs_str, cols)
    except Exception:
        # On any failure, just return unknowns and empty columns list
        try:
            pf2 = pq.ParquetFile(str(path))
            cols2 = (
                list(pf2.schema_arrow.names)
                if getattr(pf2, "schema_arrow", None) is not None
                else list(pf2.schema.names)
            )
            return (None, None, cols2)
        except Exception:
            return (None, None, [])


def read_parquet_with_bbox_filter(
    path: Path,
    bbox_out: Tuple[float, float, float, float],
    out_crs: str,
    columns: Optional[List[str]] = None,
) -> gpd.GeoDataFrame:
    """Read a GeoParquet file with a bounding box filter pushed down to pyarrow."""
    geom_col, src_crs, all_cols = get_parquet_geo_info(path)

    filtered_columns = _prepare_parquet_dataframe_columns(
        columns, all_cols, geom_col, str(path)
    )

    required = {"minx", "miny", "maxx", "maxy"}
    if not required.issubset(set(all_cols)):
        return gpd.read_parquet(path, columns=filtered_columns)

    src_crs_str = src_crs or "EPSG:4326"
    west, south, east, north = bbox_out

    (
        query_min_x,
        query_min_y,
        query_max_x,
        query_max_y,
    ) = _transform_bounding_box_for_query(
        (west, south, east, north), out_crs, src_crs_str
    )

    filters = [
        ("minx", "<=", query_max_x),
        ("maxx", ">=", query_min_x),
        ("miny", "<=", query_max_y),
        ("maxy", ">=", query_min_y),
    ]

    try:
        return gpd.read_parquet(path, filters=filters, columns=filtered_columns)
    except Exception:
        return gpd.read_parquet(path, columns=filtered_columns)


def _prepare_parquet_dataframe_columns(
    columns: Optional[List[str]],
    all_cols: List[str],
    geom_col: Optional[str],
    path: str,
) -> Optional[List[str]]:
    """Prepare column list for Parquet reading."""
    if not columns:
        return None

    _log_missing_dataframe_columns(path, columns, all_cols)
    existing_cols = [col for col in columns if col in all_cols]

    if not existing_cols:
        return [geom_col] if geom_col else None

    if geom_col and geom_col not in existing_cols:
        existing_cols.append(geom_col)

    return existing_cols


def _transform_bounding_box_for_query(
    bbox: Tuple[float, float, float, float], out_crs: str, src_crs: str
) -> Tuple[float, float, float, float]:
    """Transform bbox for spatial query."""
    try:
        return _transform_bounds_to_crs(bbox, out_crs, src_crs)
    except Exception:
        return bbox


def read_vector_with_bbox(
    path: str,
    bbox: Tuple[float, float, float, float],
    crs: str = "EPSG:4326",
    columns: Optional[List[str]] = None,
) -> gpd.GeoDataFrame:
    """Read vector data with bounding box filtering."""
    resolved = resolve_and_validate_path(path)

    if resolved.suffix.lower() == ".parquet":
        return read_parquet_with_bbox_filter(resolved, bbox, crs, columns)
    else:
        return _read_ogr_with_bounding_box(resolved, bbox, crs, columns)


def _read_ogr_with_bounding_box(
    path: Path,
    bbox: Tuple[float, float, float, float],
    crs: str,
    columns: Optional[List[str]] = None,
) -> gpd.GeoDataFrame:
    """Read OGR-supported formats with bbox filtering."""
    src_crs_str = _get_source_crs(path)
    source_bounding_box = _transform_bounding_box_to_source(bbox, crs, src_crs_str)

    try:
        gdf = _read_with_bounding_box_filter(path, source_bounding_box)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed bbox read: {e}")

    gdf = _set_crs_safely(gdf, src_crs_str)
    gdf = _filter_dataframe_columns(gdf, columns)

    return gdf


def _transform_bounding_box_to_source(
    bbox: Tuple[float, float, float, float], target_crs: str, src_crs: str
) -> Tuple[float, float, float, float]:
    """Transform bbox to source CRS for spatial filtering."""
    west, south, east, north = bbox
    bbox_geom = box(west, south, east, north)
    to_src = Transformer.from_crs(target_crs, src_crs, always_xy=True).transform
    bbox_src_geom = shp_transform(to_src, bbox_geom)
    return bbox_src_geom.bounds


def _read_with_bounding_box_filter(
    path: Path, bbox: Tuple[float, float, float, float]
) -> gpd.GeoDataFrame:
    """Read data with bbox filter using appropriate library."""
    pyogrio = get_pyogrio_module()
    if pyogrio is not None:
        return cast(gpd.GeoDataFrame, pyogrio.read_dataframe(str(path), bbox=bbox))
    else:
        return gpd.read_file(path, bbox=bbox)


def _set_crs_safely(gdf: gpd.GeoDataFrame, crs: str) -> gpd.GeoDataFrame:
    """Set CRS safely, handling None values."""
    if gdf.crs is None:
        gdf.set_crs(crs, inplace=True, allow_override=True)
    return gdf


def get_vector_bounds(
    path: str, crs: str = "EPSG:4326"
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Get bounds of vector dataset in specified CRS."""
    resolved = resolve_and_validate_path(path)

    if resolved.suffix.lower() == ".parquet":
        return _get_parquet_bounding_box(resolved, crs)
    else:
        return _get_ogr_bounding_box(resolved, crs)


def _get_ogr_bounding_box(
    path: Path, crs: str
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Get bounds from OGR-supported formats."""
    try:
        src_crs = _get_source_crs(path)
        with fiona.open(str(path)) as src:
            bounds = src.bounds
        if bounds is None:
            raise ValueError("No bounds available")
        return _transform_bounds_to_crs(bounds, src_crs, crs)
    except Exception:
        gdf = read_vector(str(path))
        return _get_geodataframe_bounding_box(gdf, crs)


def _get_parquet_bounding_box(
    path: Path, crs: str
) -> Tuple[Optional[float], Optional[float], Optional[float], Optional[float]]:
    """Get bounds from Parquet files."""
    geom_col, src_crs, cols = get_parquet_geo_info(path)

    if {"minx", "miny", "maxx", "maxy"}.issubset(set(cols)):
        try:
            gdf = read_vector(str(path))
            if gdf.empty:
                return (None, None, None, None)
            minx_s, miny_s, maxx_s, maxy_s = gdf.total_bounds
            src_crs_str = gdf.crs.to_string() if gdf.crs else "EPSG:4326"
            bounds = (float(minx_s), float(miny_s), float(maxx_s), float(maxy_s))
            return _transform_bounds_to_crs(bounds, src_crs_str, crs)
        except Exception:
            pass

    gdf = read_vector(str(path))
    return _get_geodataframe_bounding_box(gdf, crs)
