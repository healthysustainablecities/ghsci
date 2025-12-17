"""Sample points dataset loading for indicator execution.

This module is intentionally distinct from `ghsci.spatial.utils.sample_points`,
which generates sample points along network edges.

Here, `sample_points` refers to an optional *input* dataset of point geometries
(file-based) that can be injected into indicator execution context.

Design constraints:
- File paths are resolved/validated at config-load time and snapshotted into runs.context.
- Job execution should not depend on global active-project state.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping, Optional, Union

import geopandas as gpd

logger = logging.getLogger(__name__)

DEFAULT_CUSTOM_CRS = "EPSG:4326"


def generate_custom_sample_points(spec: Mapping[str, Any]) -> gpd.GeoDataFrame:
    """Placeholder custom generator.

    In the future this can use region + OSM data to generate points. For now it returns an
    empty GeoDataFrame.
    """

    # Keep shape predictable: always returns a GeoDataFrame with a geometry column.
    return gpd.GeoDataFrame(
        {"geometry": []}, geometry="geometry", crs=DEFAULT_CUSTOM_CRS
    )


def load_sample_points(spec: Union[Mapping[str, Any], Any]) -> gpd.GeoDataFrame:
    """Load sample points from a file spec, or generate them for `type=custom`.

    Args:
        spec: Either a dict-like spec (from runs.context user_config) or a Pydantic model.

    Returns:
        GeoDataFrame containing point geometries.

    Raises:
        ValueError: if the file cannot be read or does not contain point geometries.
    """

    # Support both dict-like and Pydantic model objects.
    spec_type = getattr(spec, "type", None) or (
        spec.get("type") if isinstance(spec, Mapping) else None
    )

    if spec_type == "custom":
        return generate_custom_sample_points(
            spec if isinstance(spec, Mapping) else spec.model_dump()
        )

    if spec_type != "file":
        raise ValueError(f"Invalid sample_points spec type: {spec_type!r}")

    file_val = getattr(spec, "file", None) or (
        spec.get("file") if isinstance(spec, Mapping) else None
    )
    if not isinstance(file_val, str) or not file_val.strip():
        raise ValueError("sample_points.type=file requires a non-empty 'file'")

    layer: Optional[str] = (
        getattr(spec, "layer", None)
        if not isinstance(spec, Mapping)
        else spec.get("layer")
    )
    query: Optional[str] = (
        getattr(spec, "query", None)
        if not isinstance(spec, Mapping)
        else spec.get("query")
    )

    path = Path(file_val)
    if not path.exists():
        raise ValueError(f"sample_points file does not exist: {path}")

    suffix = path.suffix.lower()
    try:
        if suffix == ".parquet":
            gdf = gpd.read_parquet(path)
        else:
            # geopandas can read .gpkg and GeoJSON via fiona
            gdf = gpd.read_file(path, layer=layer)
    except Exception as e:
        raise ValueError(f"Failed to read sample_points file {path}: {e}") from e

    if gdf is None or gdf.empty:
        # Preserve CRS if available.
        crs = gdf.crs if gdf is not None else None
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=crs)

    if gdf.geometry is None:
        raise ValueError("sample_points dataset has no geometry column")

    # Apply optional attribute filter.
    if isinstance(query, str) and query.strip():
        try:
            gdf = gdf.query(query)
        except Exception as e:
            raise ValueError(f"Invalid sample_points.query {query!r}: {e}") from e

    if gdf.empty:
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=gdf.crs)

    # Normalize to point geometries.
    geom_types = set(gdf.geometry.geom_type.dropna().unique().tolist())
    if "MultiPoint" in geom_types:
        try:
            gdf = gdf.explode(index_parts=False)
        except TypeError:
            # geopandas<0.12 compatibility
            gdf = gdf.explode()

    # Validate that remaining geometries are points.
    valid_mask = (
        gdf.geometry.notna()
        & (~gdf.geometry.is_empty)
        & (gdf.geometry.geom_type == "Point")
    )
    gdf = gdf.loc[valid_mask].copy()

    if gdf.empty:
        raise ValueError("sample_points dataset contains no valid Point geometries")

    # If CRS is missing (common in some GeoJSON workflows), default to EPSG:4326.
    if gdf.crs is None:
        logger.warning(
            "sample_points dataset has no CRS; defaulting to EPSG:4326 (GeoJSON default)"
        )
        gdf = gdf.set_crs(DEFAULT_CUSTOM_CRS)

    return gdf
