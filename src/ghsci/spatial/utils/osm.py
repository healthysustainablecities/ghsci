"""
Core OSM utilities for loading and storing OSM data in DuckDB.

Simple, direct functions for PBF and OSMnx data loading/storage.

Architecture Note:
    This module uses late imports for datasources to avoid circular dependencies.
    The dependency graph is:
        datasources/osmnx_loaders.py → utils/geometry.py (boundary normalization)
        utils/osm.py → datasources (load functions)

    Late imports inside functions (not at module level) break this cycle.
    Do NOT move these imports to module level without restructuring the architecture.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import geopandas as gpd
import pandas as pd

if TYPE_CHECKING:
    from ..storage.backends import StorageBackend


def store_pbf(
    pbf_path: str = None,
    backend: StorageBackend = None,
    strategy: str = "single_table",
    table_name: str | None = None,
    table_prefix: str | None = None,
    tags: dict[str, Any] | None = None,
    bounds: list[float] | None = None,
    crs: str | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Load PBF file and store in DuckDB.

    Args:
        pbf_path: Path to PBF file
        backend: DuckDB backend instance (creates new if None)
        strategy: Storage strategy - "single_table" or "split_by_type"
        table_name: Table name for single_table strategy (defaults to 'osm_features')
        table_prefix: Table prefix for split_by_type strategy (defaults to 'osm')
        tags: OSM tags for filtering
        bounds: Spatial bounds [minx, miny, maxx, maxy]
        crs: Target CRS for transformation
        **kwargs: Additional parameters for PBF loading

    Returns:
        Dict with storage results and summary
    """
    # Import here to avoid DuckDB initialization on module import
    from ..storage.backends import DuckDBBackend

    if pbf_path is None:
        raise ValueError("pbf_path is required")

    if not Path(pbf_path).exists():
        raise FileNotFoundError(f"PBF file not found: {pbf_path}")

    # Import here to avoid circular import
    from ..datasources import load

    gdf = load(pbf_path, format="pbf", tags=tags, bounds=bounds, crs=crs, **kwargs)

    if gdf is None or (hasattr(gdf, "empty") and gdf.empty):
        return {
            "tables": {},
            "rows": 0,
            "summary": {"total_features": 0, "tables": [], "status": "No data found"},
        }

    backend = backend or DuckDBBackend()

    if strategy == "single_table":
        table = table_name or "osm_features"
        backend.store(gdf, table)
        return {
            "tables": {table: len(gdf)},
            "rows": len(gdf),
            "summary": {
                "total_features": len(gdf),
                "tables": [table],
                "status": "Success",
            },
        }

    elif strategy == "split_by_type":
        prefix = table_prefix or "osm"
        results = {}
        for geom_type in gdf.geometry.geom_type.unique():
            subset = gdf[gdf.geometry.geom_type == geom_type]
            table = f"{prefix}_{geom_type.lower()}"
            backend.store(subset, table)
            results[table] = len(subset)

        total = sum(results.values())
        return {
            "tables": results,
            "rows": total,
            "summary": {
                "total_features": total,
                "tables": list(results.keys()),
                "status": "Success",
            },
        }

    else:
        raise ValueError(f"Unknown strategy: {strategy}")


def store_place(
    place: str,
    backend: StorageBackend = None,
    strategy: str = "split_by_type",
    table_name: str | None = None,
    table_prefix: str | None = None,
    *,
    tags: dict[str, Any] | None = None,
    bounds: list[float] | None = None,
    crs: str | None = None,
    **kwargs,
) -> dict[str, Any]:
    """Load OSM data from Overpass API and store in DuckDB.

    Args:
        place: Place name (e.g., "Turin, Italy")
        backend: DuckDB backend instance (creates new if None)
        strategy: Storage strategy - "single_table" or "split_by_type"
        table_name: Table name for single_table strategy (defaults to 'osm_features')
        table_prefix: Table prefix for split_by_type strategy (defaults to 'osm')
        tags: OSM tags for filtering
        bounds: Spatial bounds [minx, miny, maxx, maxy]
        crs: Target CRS for transformation
        **kwargs: Additional parameters for OSMnx loading

    Returns:
        Dict with storage results and summary
    """
    # Import here to avoid DuckDB initialization on module import
    # Import here to avoid circular import
    from ..datasources import load
    from ..storage.backends import DuckDBBackend

    gdfs = load(
        place, format="osmnx_features", tags=tags, bounds=bounds, crs=crs, **kwargs
    )

    # Standard empty check using same logic as store_pbf
    if gdfs is None or (hasattr(gdfs, "empty") and gdfs.empty):
        return {
            "tables": {},
            "rows": 0,
            "summary": {"total_features": 0, "tables": [], "status": "No data found"},
        }

    # Handle both dict and single GeoDataFrame cases
    if isinstance(gdfs, dict):
        # Multiple feature types - flatten to single GeoDataFrame for consistent handling
        all_data = []
        for feature_type, gdf in gdfs.items():
            if gdf is not None and not gdf.empty:
                gdf = gdf.copy()
                gdf["feature_type"] = feature_type
                all_data.append(gdf)

        if not all_data:
            return {
                "tables": {},
                "rows": 0,
                "summary": {
                    "total_features": 0,
                    "tables": [],
                    "status": "No data found",
                },
            }

        # Combine all data into single GeoDataFrame
        combined_gdf = gpd.GeoDataFrame(
            pd.concat(all_data, ignore_index=True),
            crs=all_data[0].crs if all_data else None,
        )
    else:
        # Single GeoDataFrame
        combined_gdf = gdfs

    # Now use the same storage logic as store_pbf
    backend = backend or DuckDBBackend()

    if strategy == "single_table":
        table = table_name or "osm_features"
        backend.store(combined_gdf, table)
        return {
            "tables": {table: len(combined_gdf)},
            "rows": len(combined_gdf),
            "summary": {
                "total_features": len(combined_gdf),
                "tables": [table],
                "status": "Success",
            },
        }

    elif strategy == "split_by_type":
        prefix = table_prefix or "osm"
        results = {}

        if isinstance(gdfs, dict):
            # Use OSMnx feature types for table naming
            for feature_type, gdf in gdfs.items():
                if gdf is not None and not gdf.empty:
                    table = f"{prefix}_{feature_type.lower()}"
                    backend.store(gdf, table)
                    results[table] = len(gdf)
        else:
            # Use geometry types for table naming (fallback)
            for geom_type in combined_gdf.geometry.geom_type.unique():
                subset = combined_gdf[combined_gdf.geometry.geom_type == geom_type]
                table = f"{prefix}_{geom_type.lower()}"
                backend.store(subset, table)
                results[table] = len(subset)

        total = sum(results.values())
        return {
            "tables": results,
            "rows": total,
            "summary": {
                "total_features": total,
                "tables": list(results.keys()),
                "status": "Success",
            },
        }

    else:
        raise ValueError(f"Unknown strategy: {strategy}")
