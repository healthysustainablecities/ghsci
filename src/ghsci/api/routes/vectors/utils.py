"""Utility functions for vector tile processing."""

from pathlib import Path
from typing import Optional

import geopandas as gpd
import numpy as np
from fastapi import HTTPException

import ghsci.settings as settings_mod
from ghsci.settings.loader import get_active_project, get_projects_root


def resolve_and_validate_path(path: str) -> Path:
    """Resolve a user-provided path against allowed base directories.

    Uses secure path validation with Path.is_relative_to() to prevent
    path traversal attacks while maintaining allowlist functionality.
    """
    from ghsci.settings.loader import get_output_dir

    project_output_dir: Optional[Path] = None
    try:
        project_output_dir = get_output_dir()
    except RuntimeError:
        # No active project: still allow core dirs (working/data) for local workflows/tests.
        project_output_dir = None

    allowlist = [
        settings_mod.get_settings().core.data_dir.resolve(),
        settings_mod.get_settings().core.working_dir.resolve(),
    ]
    if project_output_dir is not None:
        allowlist.insert(0, project_output_dir.resolve())

    # Include active project's root (and common subdirs) in resolution/allowlist
    try:
        from ghsci.settings.loader import get_active_project_name

        # Always include the projects root to allow reading outputs from any project
        try:
            projects_root = get_projects_root()
            allowlist.append(projects_root.resolve())
        except Exception:
            pass

        # Prefer active project subdirectories (stricter, but keep root as a broader allowlist)
        active = get_active_project()
        if active:
            project_name = get_active_project_name()
            if project_name:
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
            trial = (
                settings_mod.get_settings().core.project_root / candidate
            ).resolve()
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


from .dependencies import require_mvt


def create_empty_mvt_tile(
    zoom: int, tile_x: int, tile_y: int, layer_name: str = "layer"
) -> bytes:
    """Create an empty MVT tile for the given tile coordinates.

    MapLibre GL JS expects a valid MVT tile. According to mapbox-vector-tile
    library documentation, empty tiles should use the dictionary format where
    keys are layer names.

    Args:
        zoom: Zoom level
        tile_x: Tile X coordinate
        tile_y: Tile Y coordinate
        layer_name: Name of the layer in the MVT (default: "layer")

    Returns:
        bytes: Valid empty MVT tile bytes
    """
    mvt = require_mvt()
    import mercantile

    # Get tile bounds for quantize_bounds option
    west, south, east, north = mercantile.bounds(tile_x, tile_y, zoom)

    # Use the dictionary format expected by mapbox-vector-tile
    # Key is layer name, value is layer specification
    tile_specification = {
        layer_name: {"name": layer_name, "features": []}  # Empty features list
    }

    # Encode with proper options
    default_options = {
        "quantize_bounds": (west, south, east, north),
        "extents": 4096,
    }

    try:
        invalid_handler = getattr(mvt, "encoder").on_invalid_geometry_make_valid
        if invalid_handler:
            default_options["on_invalid_geometry"] = invalid_handler
    except Exception:
        pass

    return mvt.encode(tile_specification, default_options=default_options)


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
