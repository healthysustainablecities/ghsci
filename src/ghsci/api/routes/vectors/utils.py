"""Utility functions for vector tile processing."""

import hashlib
import math
from pathlib import Path
from typing import List, Optional, Tuple, cast

import geopandas as gpd
import numpy as np
from fastapi import HTTPException
from pyproj import Transformer
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform as shp_transform

from ghsci.settings import settings
from ghsci.settings.loader import get_active_project, get_projects_root


def resolve_and_validate_path(path: str) -> Path:
    """Resolve a user-provided path against allowed base directories.

    Uses secure path validation with Path.is_relative_to() to prevent
    path traversal attacks while maintaining allowlist functionality.
    """
    from ghsci.settings.loader import get_project_output_dir

    try:
        project_output_dir = get_project_output_dir()
    except RuntimeError:
        # No active project - raise error instead of using fallback
        raise HTTPException(
            status_code=400,
            detail="No active project selected. Please select a project before accessing vector data.",
        )

    allowlist = [
        project_output_dir.resolve(),
        settings.core.data_dir.resolve(),
        settings.core.working_dir.resolve(),
    ]

    # Include active project's root (and common subdirs) in resolution/allowlist
    try:
        from ghsci.settings.loader import get_active_project_name

        active = get_active_project()
        if active:
            project_name = get_active_project_name()
            if project_name:
                projects_root = get_projects_root()
                project_root = (projects_root / project_name).resolve()
            allowlist.extend(
                [
                    project_root,
                    (project_root / "data").resolve(),
                    (project_root / "output").resolve(),
                    (project_root / "working").resolve(),
                ]
            )
    except Exception:
        # If project metadata is unavailable, proceed with core dirs only
        pass

    candidate = Path(path)

    # Quick reject of URL-like inputs and potentially dangerous patterns
    path_str = str(candidate)
    if path_str.startswith(("http://", "https://", "file://")) or ".." in path_str:
        raise HTTPException(
            status_code=400, detail="Only local filesystem paths are supported"
        )

    resolved: Optional[Path] = None
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        # Try resolving relative to each base (core dirs and active project dirs)
        for base in allowlist:
            trial = (base / candidate).resolve()
            if trial.exists():
                resolved = trial
                break
        # Fallback: project root relative (useful during dev)
        if resolved is None:
            trial = (settings.core.PROJECT_ROOT / candidate).resolve()
            if trial.exists():
                resolved = trial

    if resolved is None or not resolved.exists():
        raise HTTPException(status_code=404, detail=f"Vector file not found: {path}")

    # Secure allowlist validation using Path.is_relative_to()
    # This prevents path traversal attacks more reliably than string operations
    is_allowed = False
    for base in allowlist:
        try:
            if resolved.is_relative_to(base):
                is_allowed = True
                break
        except ValueError:
            # is_relative_to() can raise ValueError for some edge cases
            continue

    if not is_allowed:
        raise HTTPException(
            status_code=403, detail="Access to this path is not allowed"
        )

    return resolved


def etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    """Check if ETag matches If-None-Match header."""
    if not if_none_match:
        return False
    tokens = [t.strip() for t in if_none_match.split(",")]
    normalized = set()
    for t in tokens:
        t = t.strip()
        if t == "*":
            return True
        # Remove optional weak validator and quotes
        if t.startswith("W/"):
            t = t[2:]
        t = t.strip('"')
        if t:
            normalized.add(t)
    return etag in normalized


def tile_coordinates_to_lonlat_bounds(
    zoom: int, tile_x: int, tile_y: int
) -> Tuple[float, float, float, float]:
    """Return the WGS84 lon/lat bounds for an XYZ tile."""
    tiles_per_side = 2**zoom
    longitude_left = tile_x / tiles_per_side * 360.0 - 180.0
    longitude_right = (tile_x + 1) / tiles_per_side * 360.0 - 180.0
    latitude_top = math.degrees(
        math.atan(math.sinh(math.pi * (1 - 2 * tile_y / tiles_per_side)))
    )
    latitude_bottom = math.degrees(
        math.atan(math.sinh(math.pi * (1 - 2 * (tile_y + 1) / tiles_per_side)))
    )
    return (longitude_left, latitude_bottom, longitude_right, latitude_top)


def clean_geodataframe_data(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Clean GeoDataFrame data for serialization, handling non-finite values."""
    if gdf.empty:
        return gdf

    try:
        geometry_column = gdf.geometry.name
        non_geometry_columns = [col for col in gdf.columns if col != geometry_column]

        if non_geometry_columns:
            for col in non_geometry_columns:
                # For numeric columns, replace infinite values with NaN
                if gdf[col].dtype.kind in ("f", "i"):
                    gdf[col] = gdf[col].replace([np.inf, -np.inf], np.nan)
        return gdf

    except Exception:
        # Fallback to original GeoDataFrame if cleaning fails
        return gdf


def select_attributes(
    gdf: gpd.GeoDataFrame, attributes_to_keep: Optional[List[str]]
) -> gpd.GeoDataFrame:
    """Keep only geometry and optionally id plus a whitelist of attributes."""
    geometry_column = str(gdf.geometry.name)
    if not attributes_to_keep:
        cols = []
        if "id" in gdf.columns:
            cols.append("id")
        cols.append(geometry_column)
        return gdf[cols]
    cols = [c for c in attributes_to_keep if c in gdf.columns]
    if "id" in gdf.columns and "id" not in cols:
        cols.insert(0, "id")
    if geometry_column not in cols:
        cols.append(geometry_column)
    return gdf[cols]


def simplify_by_zoom(gdf: gpd.GeoDataFrame, zoom: int) -> gpd.GeoDataFrame:
    """Simplify geometry more at low zooms to keep tiles light."""
    # Tunable: at z=0 a coarse tolerance, tapering down as zoom grows
    base_tolerance = 0.5  # degrees at z=0; adjust with data scale
    tolerance = base_tolerance / (2 ** max(0, zoom - 2))
    try:
        gdf["geometry"] = gdf.geometry.simplify(tolerance, preserve_topology=True)
        gdf = gdf[~gdf.geometry.is_empty & gdf.geometry.is_valid]
    except Exception:
        pass
    return gdf


def transform_bounding_box_to_crs(
    bounding_box: Tuple[float, float, float, float], from_crs: str, to_crs: str
) -> Tuple[float, float, float, float]:
    """Transform bounding box from one CRS to another."""
    west, south, east, north = bounding_box
    bounding_box_geometry = box(west, south, east, north)
    transformer = Transformer.from_crs(from_crs, to_crs, always_xy=True)
    transformed = shp_transform(transformer.transform, bounding_box_geometry)
    return transformed.bounds


def validate_zoom_level(z: int) -> None:
    """Validate zoom level against configured limits."""
    if z < settings.core.vector_tile_minzoom or z > settings.core.vector_tile_maxzoom:
        raise HTTPException(
            status_code=400,
            detail=f"Zoom level {z} out of range [{settings.core.vector_tile_minzoom}, {settings.core.vector_tile_maxzoom}]",
        )
