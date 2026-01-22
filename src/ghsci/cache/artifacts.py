"""Artifact adapters for different data formats (Parquet, GeoParquet, COG)."""

import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np

try:
    import geopandas as gpd
    import networkx as nx
    import osmnx as ox
    import pandas as pd
except ImportError:
    gpd = None  # type: ignore
    nx = None  # type: ignore
    ox = None  # type: ignore
    pd = None  # type: ignore

logger = logging.getLogger(__name__)

#
# NetworkX graph artifacts (GeoPackage)
#


def save_graph_to_geopackage(graph: Any, output_path: Path) -> Dict[str, Any]:
    """Save NetworkX graph to GeoPackage format using OSMnx.

    Args:
        graph: NetworkX graph (MultiDiGraph from OSMnx)
        output_path: Path to save GeoPackage file

    Returns:
        Pointer dict with format, path, size_bytes, created_at, aux metadata
    """
    if ox is None:
        raise ImportError("osmnx is required for graph GeoPackage storage")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Save graph using OSMnx (handles all attribute types natively)
    ox.save_graph_geopackage(graph, str(output_path))

    # Calculate size
    size_bytes = output_path.stat().st_size

    # Extract graph metadata
    graph_attrs = graph.graph if hasattr(graph, "graph") else {}
    crs = graph_attrs.get("crs", None)
    bounds = None
    if hasattr(graph, "nodes") and len(graph.nodes) > 0:
        # Calculate bounds from node coordinates
        x_coords = []
        y_coords = []
        for _, data in graph.nodes(data=True):
            if "x" in data:
                x_coords.append(data["x"])
            if "y" in data:
                y_coords.append(data["y"])
        if x_coords and y_coords:
            bounds = (min(x_coords), min(y_coords), max(x_coords), max(y_coords))

    pointer = {
        "format": "geopackage",
        "path": str(output_path),
        "size_bytes": size_bytes,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "aux": {
            "crs": str(crs) if crs else None,
            "bounds": bounds,
            "node_count": graph.number_of_nodes(),
            "edge_count": graph.number_of_edges(),
        },
    }

    return pointer


def load_graph_from_geopackage(pointer: Dict[str, Any]) -> Any:
    """Load NetworkX graph from GeoPackage file.

    Args:
        pointer: Pointer dict from save_graph_to_geopackage

    Returns:
        NetworkX graph (MultiDiGraph)
    """
    if ox is None:
        raise ImportError("osmnx is required for graph loading")
    if gpd is None:
        raise ImportError("geopandas is required for graph loading")

    gpkg_path = Path(pointer["path"])
    if not gpkg_path.exists():
        raise FileNotFoundError(f"GeoPackage file not found: {gpkg_path}")

    # Load using geopandas + graph_from_gdfs (compatible with all osmnx versions)
    # OSMnx saves graphs as 'nodes' and 'edges' layers in GeoPackage
    try:
        # Try the newer osmnx method first (if available)
        if hasattr(ox, "load_graph_geopackage"):
            graph = ox.load_graph_geopackage(str(gpkg_path))
            return graph
    except AttributeError:
        pass

    # Fallback: read GeoPackage layers and convert to graph
    try:
        # Read nodes and edges layers from GeoPackage
        gdf_nodes = gpd.read_file(str(gpkg_path), layer="nodes")
        gdf_edges = gpd.read_file(str(gpkg_path), layer="edges")

        # Set proper indexes (OSMnx format)
        if "osmid" in gdf_nodes.columns:
            gdf_nodes = gdf_nodes.set_index("osmid")

        # Edges should have MultiIndex (u, v, key)
        edge_index_cols = ["u", "v", "key"]
        if all(col in gdf_edges.columns for col in edge_index_cols):
            gdf_edges = gdf_edges.set_index(edge_index_cols)
        elif all(col in gdf_edges.columns for col in ["u", "v"]):
            # If no 'key' column, add default key=0
            gdf_edges["key"] = 0
            gdf_edges = gdf_edges.set_index(edge_index_cols)

        # Convert GeoDataFrames back to graph
        graph = ox.graph_from_gdfs(gdf_nodes, gdf_edges)
        return graph
    except Exception as e:
        raise RuntimeError(
            f"Failed to load graph from GeoPackage {gpkg_path}: {e}"
        ) from e


def save_geodataframe_to_geoparquet(gdf: Any, output_path: Path) -> Dict[str, Any]:
    """Save GeoDataFrame to GeoParquet format.

    Args:
        gdf: GeoDataFrame
        output_path: Path to save GeoParquet file

    Returns:
        Pointer dict with format, path, size_bytes, created_at, aux metadata
    """
    if gpd is None:
        raise ImportError("geopandas is required for GeoParquet storage")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Flip coordinates for MapLibre compatibility (OSM data is lat/lon, MapLibre expects lon/lat)
    from ghsci.spatial.utils.geometry import flip_coordinates_for_maplibre

    gdf = flip_coordinates_for_maplibre(gdf)

    # Save to GeoParquet
    gdf.to_parquet(output_path, index=False)

    # Calculate size
    size_bytes = output_path.stat().st_size

    # Extract metadata
    crs = str(gdf.crs) if gdf.crs else None
    bounds = gdf.total_bounds.tolist() if not gdf.empty else None

    pointer = {
        "format": "geoparquet",
        "path": str(output_path),
        "size_bytes": size_bytes,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "aux": {
            "crs": crs,
            "bounds": bounds,
            "row_count": len(gdf),
        },
    }

    return pointer


def load_geodataframe_from_geoparquet(pointer: Dict[str, Any]) -> Any:
    """Load GeoDataFrame from GeoParquet file.

    Args:
        pointer: Pointer dict from save_geodataframe_to_geoparquet

    Returns:
        GeoDataFrame
    """
    if gpd is None:
        raise ImportError("geopandas is required for GeoParquet loading")

    parquet_path = Path(pointer["path"])

    if not parquet_path.exists():
        raise FileNotFoundError(f"GeoParquet file not found: {parquet_path}")

    # Load GeoParquet
    gdf = gpd.read_parquet(parquet_path)

    return gdf


def save_raster_to_cog(
    raster: Any, output_path: Path, compression: str = "lzw"
) -> Dict[str, Any]:
    """Save raster to COG (Cloud Optimized GeoTIFF) format.

    Args:
        raster: xarray DataArray with rioxarray extension or rasterio dataset
        output_path: Path to save COG
        compression: Compression algorithm (default: "lzw")

    Returns:
        Pointer dict with format, path, size_bytes, created_at, aux metadata
    """
    try:
        import rioxarray
    except ImportError:
        raise ImportError(
            "rioxarray is required for COG storage. Install with: pip install rioxarray"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Handle xarray DataArray
    if hasattr(raster, "rio"):
        # Use rioxarray's built-in COG support
        raster.rio.to_raster(
            str(output_path),
            driver="COG",
            compress=compression,
            blockxsize=512,
            blockysize=512,
        )

        # Extract metadata from source raster
        crs = str(raster.rio.crs) if raster.rio.crs else None
        bounds = raster.rio.bounds() if hasattr(raster.rio, "bounds") else None
        resolution = None
        if hasattr(raster.rio, "resolution"):
            res = raster.rio.resolution()
            resolution = (abs(res[0]), abs(res[1])) if res else None
    else:
        # Assume rasterio dataset - use rio-cogeo
        try:
            import rio_cogeo
        except ImportError:
            raise ImportError(
                "rio-cogeo is required for rasterio dataset conversion. Install with: pip install rio-cogeo"
            )

        rio_cogeo.cog_translate(
            raster,
            str(output_path),
            {
                "compress": compression,
                "blockxsize": 512,
                "blockysize": 512,
                "overview_resampling": "nearest",
            },
        )

        # Extract metadata from rasterio dataset
        crs = str(raster.crs) if hasattr(raster, "crs") else None
        bounds = raster.bounds if hasattr(raster, "bounds") else None
        resolution = None

    # Verify output was created
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError(f"COG file was not created or is empty: {output_path}")

    pointer = {
        "format": "cog",
        "path": str(output_path),
        "size_bytes": output_path.stat().st_size,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "aux": {
            "crs": crs,
            "bounds": bounds,
            "resolution": resolution,
            "compression": compression,
        },
    }

    return pointer


def load_raster_from_cog(pointer: Dict[str, Any]) -> Any:
    """Load raster from COG file.

    Args:
        pointer: Pointer dict from save_raster_to_cog

    Returns:
        xarray DataArray (with rioxarray extension)
    """
    try:
        import rioxarray
    except ImportError:
        raise ImportError(
            "rioxarray is required for COG loading. Install with: pip install rioxarray"
        )

    cog_path = Path(pointer["path"])

    if not cog_path.exists():
        raise FileNotFoundError(f"COG file not found: {cog_path}")

    # Load using rioxarray (supports COG range reads)
    da = rioxarray.open_rasterio(cog_path)

    return da
