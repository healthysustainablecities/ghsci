"""
OSMnx utilities for network analysis.

Domain-specific functions for OSMnx operations with storage integration.

Architecture Note:
    This module uses late imports for datasources to avoid circular dependencies.
    Late imports inside functions (not at module level) break the cycle.
    Do NOT move these imports to module level without restructuring the architecture.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import networkx as nx
import osmnx as ox
import pandas as pd
import rustworkx as rx

ox.settings.all_oneway = True

from ghsci.spatial.storage.backends import DuckDBBackend, StorageBackend

logger = logging.getLogger(__name__)

# Configuration constants
DEFAULT_TOLERANCE = 12.0  # meters
DEFAULT_NETWORK_TYPE = "walk"


def store_network(
    graph: nx.MultiDiGraph, backend: StorageBackend = None, area_name: str = None
) -> dict[str, Any]:
    """Store OSMnx network in storage backend."""
    if graph is None:
        raise ValueError("Graph cannot be None")

    backend = backend or DuckDBBackend()

    # Extract components using OSMnx directly
    nodes_gdf, edges_gdf = ox.graph_to_gdfs(graph)

    if nodes_gdf.empty or edges_gdf.empty:
        logger.warning("Empty graph components")
        return {"nodes": 0, "edges": 0, "area_name": area_name, "status": "empty"}

    # Store components
    prefix = f"{area_name}_" if area_name else ""

    try:
        backend.store(
            nodes_gdf.reset_index(), f"{prefix}nodes", data_type="geodataframe"
        )
        backend.store(
            edges_gdf.reset_index(), f"{prefix}edges", data_type="geodataframe"
        )

        return {
            "nodes": len(nodes_gdf),
            "edges": len(edges_gdf),
            "area_name": area_name,
            "status": "success",
        }
    except Exception as e:
        logger.error(f"Failed to store network: {e}")
        return {
            "nodes": 0,
            "edges": 0,
            "area_name": area_name,
            "status": "error",
            "error": str(e),
        }


def store_place_network(
    place: str,
    backend: StorageBackend = None,
    area_name: str = None,
    network_type: str = "walk",
    **kwargs,
) -> dict[str, Any]:
    """Download and store place network using OSMnx."""
    if not place:
        raise ValueError("Place name is required")

    backend = backend or DuckDBBackend()
    area_name = area_name or place.replace(", ", "_").replace(" ", "_")

    try:
        # Load graph using the enhanced loader with caching
        from ..datasources.loaders import load_osmnx_graph

        graph = load_osmnx_graph(place=place, network_type=network_type, **kwargs)

        if graph is None or not graph.nodes():
            return {"nodes": 0, "edges": 0, "area_name": area_name, "status": "no_data"}

        # Store the network
        return store_network(graph, backend, area_name)

    except Exception as e:
        logger.error(f"Failed to download/store place network for {place}: {e}")
        return {
            "nodes": 0,
            "edges": 0,
            "area_name": area_name,
            "status": "error",
            "error": str(e),
        }


def load_nxgraph(
    type: str = None,
    schema: str = None,
    backend: StorageBackend = None,
    crs: str = None,
) -> nx.MultiDiGraph:
    """Load graph from storage backend into NetworkX format.

    Raises:
        Exception: Propagates any errors from storage backend retrieval.
    """
    if backend is None:
        backend = DuckDBBackend()

    if type is None:
        prefix = ""
    else:
        prefix = f"{type.replace(' ', '_').lower()}_"

    nodes_df = backend.retrieve(f"{prefix}nodes", schema=schema)
    edges_df = backend.retrieve(f"{prefix}edges", schema=schema)

    if nodes_df.empty or edges_df.empty:
        logger.warning("No data found in storage")
        return nx.MultiDiGraph()

    # Convert to NetworkX graph
    G = nx.MultiDiGraph()

    # Determine which coordinate columns exist
    coord_cols = [c for c in ["y", "x", "lat", "lon"] if c in nodes_df.columns]

    # Add nodes using bulk operation with itertuples (much faster than iterrows)
    def _build_node_data(row):
        node_id = getattr(row, "osmid", row.Index)
        node_data = {}
        for col in coord_cols:
            val = getattr(row, col, None)
            if val is not None and pd.notna(val):
                node_data[col] = float(val)
        return (node_id, node_data)

    G.add_nodes_from(_build_node_data(row) for row in nodes_df.itertuples())

    # Determine which edge attribute columns exist
    edge_attr_cols = [c for c in ["osmid", "oneway", "length"] if c in edges_df.columns]
    has_u = "u" in edges_df.columns
    has_v = "v" in edges_df.columns
    has_key = "key" in edges_df.columns

    # Add edges using bulk operation with itertuples
    def _build_edge_data(row):
        u = getattr(row, "u", None) if has_u else None
        v = getattr(row, "v", None) if has_v else None
        if u is None or v is None:
            return None
        key = getattr(row, "key", 0) if has_key else 0
        edge_data = {}
        for col in edge_attr_cols:
            val = getattr(row, col, None)
            if val is not None and pd.notna(val):
                if col == "length":
                    edge_data[col] = float(val)
                elif col == "oneway":
                    edge_data[col] = bool(val)
                else:
                    edge_data[col] = str(val)
        return (u, v, key, edge_data)

    G.add_edges_from(
        edge
        for edge in (_build_edge_data(row) for row in edges_df.itertuples())
        if edge is not None
    )

    # Attempt to set CRS on the graph for downstream IO functions (e.g., OSMnx XML writer)
    try:
        # 1) Explicit override via function parameter
        if crs:
            G.graph["crs"] = crs
            return G

        detected_crs = None

        # Prefer CRS coming directly from restored GeoDataFrames
        if hasattr(nodes_df, "crs") and getattr(nodes_df, "crs", None):
            detected_crs = str(nodes_df.crs)
        elif hasattr(edges_df, "crs") and getattr(edges_df, "crs", None):
            detected_crs = str(edges_df.crs)

        # Fallback: read from stored metadata (including spatial_metadata.original_crs)
        if detected_crs is None and hasattr(backend, "get_info"):
            try:
                nodes_info = backend.get_info(f"{prefix}nodes", schema=schema)
            except Exception:
                nodes_info = None
            try:
                edges_info = backend.get_info(f"{prefix}edges", schema=schema)
            except Exception:
                edges_info = None

            for info in (nodes_info, edges_info):
                if not info:
                    continue
                metadata = info.get("metadata") if isinstance(info, dict) else None
                if isinstance(metadata, dict):
                    detected_crs = metadata.get("crs")
                    if not detected_crs:
                        spatial_meta = metadata.get("spatial_metadata")
                        if isinstance(spatial_meta, dict):
                            detected_crs = spatial_meta.get("original_crs")
                if detected_crs:
                    break

        # Set if found (no heuristic defaulting)
        if detected_crs:
            G.graph["crs"] = detected_crs
    except Exception as e:
        logger.debug(f"Could not determine/set CRS for loaded graph: {e}")

    return G


def load_pygraph(
    type: str = None, schema: str = None, backend: StorageBackend = None
) -> rx.PyGraph:
    """Load graph from storage backend into rustworkx format.

    Raises:
        Exception: Propagates any errors from storage backend retrieval.
    """
    if backend is None:
        backend = DuckDBBackend()

    if type is None:
        prefix = ""
    else:
        prefix = f"{type.replace(' ', '_').lower()}_"

    nodes_df = backend.retrieve(f"{prefix}nodes", schema=schema)
    edges_df = backend.retrieve(f"{prefix}edges", schema=schema)

    if nodes_df.empty or edges_df.empty:
        logger.warning("No data found in storage")
        return rx.PyGraph()

    # Convert to rustworkx graph
    rw_graph = rx.PyGraph()
    rw_graph.add_nodes_from(range(len(nodes_df)))

    # Build node map using vectorized access (faster than iterating)
    osmid_series = nodes_df["osmid"]
    node_map = dict(zip(osmid_series, range(len(osmid_series))))

    # Determine which coordinate columns exist
    coord_cols = [c for c in ["y", "x", "lat", "lon"] if c in nodes_df.columns]

    # Add node data using itertuples (much faster than iterrows)
    for row in nodes_df.itertuples():
        node_data = {"osmid": int(row.osmid)}
        for col in coord_cols:
            val = getattr(row, col, None)
            if val is not None and pd.notna(val):
                node_data[col] = float(val)
        rw_graph[row.Index] = node_data

    # Determine which edge attribute columns exist
    edge_attr_cols = [
        c for c in ["key", "osmid", "oneway", "length"] if c in edges_df.columns
    ]

    # Add edges using itertuples
    for row in edges_df.itertuples():
        source = row.u
        target = row.v

        if source in node_map and target in node_map:
            edge_data = {}
            for col in edge_attr_cols:
                val = getattr(row, col, None)
                if col == "key":
                    edge_data[col] = (
                        int(val) if val is not None and pd.notna(val) else 0
                    )
                elif col == "length":
                    edge_data[col] = (
                        float(val) if val is not None and pd.notna(val) else 0.0
                    )
                elif col == "oneway":
                    edge_data[col] = (
                        bool(val) if val is not None and pd.notna(val) else True
                    )
                else:
                    edge_data[col] = (
                        str(val) if val is not None and pd.notna(val) else ""
                    )

            rw_graph.add_edge(node_map[source], node_map[target], edge_data)

    return rw_graph


def save_graph(
    graph: nx.MultiDiGraph, path: str, *, format: str | None = None, **kwargs
) -> None:
    """Save NetworkX graph using OSMnx functions.

    Args:
        graph: NetworkX MultiDiGraph to save
        path: Output file path
        format: Format to save as (auto-detected from path if None)
        **kwargs: Additional arguments passed to OSMnx save functions
    """
    if graph is None:
        raise ValueError("Graph cannot be None")

    if not isinstance(graph, nx.MultiDiGraph):
        raise TypeError("Graph must be a NetworkX MultiDiGraph")

    # Auto-detect format from path if not specified
    if format is None:
        path_obj = Path(path)
        suffix = path_obj.suffix.lower()

        format_mapping = {".graphml": "graphml", ".gpkg": "gpkg", ".xml": "xml"}
        format = format_mapping.get(suffix, "graphml")

    # Use OSMnx functions directly
    if format == "graphml":
        ox.save_graphml(graph, path, **kwargs)
    elif format == "gpkg":
        ox.save_graph_geopackage(graph, path, **kwargs)
    elif format == "xml":
        ox.save_graph_xml(graph, path, **kwargs)
    else:
        raise ValueError(f"Unsupported format: {format}. Use .graphml, .gpkg, or .xml")

    logger.info(f"Saved graph as {format}: {path}")


# Convenience functions that directly use OSMnx
def save_graphml(graph: nx.MultiDiGraph, path: str, **kwargs) -> None:
    """Save graph as GraphML using OSMnx."""
    ox.save_graphml(graph, path, **kwargs)


def save_graph_geopackage(graph: nx.MultiDiGraph, path: str, **kwargs) -> None:
    """Save graph as GeoPackage using OSMnx."""
    ox.save_graph_geopackage(graph, path, **kwargs)


def save_graph_xml(graph: nx.MultiDiGraph, path: str, **kwargs) -> None:
    """Save graph as XML using OSMnx."""
    ox.save_graph_xml(graph, path, **kwargs)
