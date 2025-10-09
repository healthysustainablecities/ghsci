"""Vector dataset validation utilities.

Provides lightweight, reusable validation for vector files across formats
(GeoJSON, Shapefile, GeoPackage, GeoParquet), returning metadata and
typed errors. Designed to reuse existing reader/path validation code.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from .readers import get_parquet_geo_info, get_vector_bounds, read_vector
from .utils import resolve_and_validate_path


def _infer_format_from_suffix(path: Path) -> str:
    suffix = path.suffix.lower()
    # Handle common cases; shapefile main file is .shp
    if suffix in {".geojson", ".json"}:
        return "geojson"
    if suffix in {".gpkg"}:
        return "gpkg"
    if suffix in {".parquet"}:
        return "parquet"
    if suffix in {".shp"}:
        return "shapefile"
    return suffix.lstrip(".") or "unknown"


def _collect_geometry_types(gdf) -> List[str]:  # type: ignore
    try:
        # geopandas returns a pandas Series; unique() -> ndarray of strings
        unique = getattr(gdf.geometry, "geom_type", None)
        if unique is None:
            return []
        vals = list(map(str, unique.unique()))
        return vals
    except Exception:
        return []


def validate_vector_file(
    path: str,
    expect: str = "any",
) -> Dict[str, Any]:
    """Validate a vector file and return lightweight metadata.

    Reuses path validation and readers to avoid code duplication.
    May raise HTTPException with appropriate status codes.
    """
    resolved = resolve_and_validate_path(path)

    fmt = _infer_format_from_suffix(resolved)

    # Bounds in WGS84 (west, south, east, north)
    west: Optional[float]
    south: Optional[float]
    east: Optional[float]
    north: Optional[float]
    west, south, east, north = get_vector_bounds(str(resolved), crs="EPSG:4326")

    # Load minimal dataframe; prefer reading only necessary columns where possible
    gdf = None
    try:
        if resolved.suffix.lower() == ".parquet":
            # Try to read only geometry column via readers utilities
            geom_col, src_crs, _ = get_parquet_geo_info(resolved)
            if geom_col:
                gdf = read_vector(str(resolved), columns=[geom_col])
            else:
                gdf = read_vector(str(resolved))
        else:
            gdf = read_vector(str(resolved))
    except HTTPException:
        # Propagate typed HTTP exceptions coming from readers
        raise
    except Exception as e:
        # Unsupported/invalid format
        raise HTTPException(status_code=400, detail=f"Failed to read vector data: {e}")

    if gdf is None:
        raise HTTPException(status_code=400, detail="Unable to read vector data")

    geometry_types = _collect_geometry_types(gdf)
    feature_count = int(getattr(gdf, "shape", (0, 0))[0])
    crs = str(gdf.crs) if getattr(gdf, "crs", None) else None

    # Enforce expectations if requested
    if expect == "polygon":
        if not any(t in {"Polygon", "MultiPolygon"} for t in geometry_types):
            raise HTTPException(
                status_code=422,
                detail="File does not contain Polygon or MultiPolygon geometries",
            )

    return {
        "ok": True,
        "format": fmt,
        "crs": crs,
        "geometryTypes": geometry_types,
        "featureCount": feature_count,
        "bbox": [west, south, east, north],
        # Placeholder for multi-layer sources; readers currently return a single layer
        "layerNames": [],
        "errors": [],
    }
