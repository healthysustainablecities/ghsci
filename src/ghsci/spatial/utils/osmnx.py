"""
OSMnx utilities for network analysis.

Domain-specific functions for OSMnx operations with storage integration.
"""

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

import geopandas as gpd
import networkx as nx
import osmnx as ox
ox.settings.all_oneway = True

import pandas as pd
import rustworkx as rx
import numpy as np
from pathlib import Path

from ghsci.settings import settings
from ghsci.spatial.datasources import load
from ghsci.spatial.storage.backends import DuckDBBackend, StorageBackend

logger = logging.getLogger(__name__)

# Configuration constants
DEFAULT_TOLERANCE = 12.0  # meters
DEFAULT_NETWORK_TYPE = "walk"


def store_network(graph: nx.MultiDiGraph, backend: StorageBackend = None, 
                 area_name: str = None) -> Dict[str, Any]:
    """Store OSMnx network in storage backend."""
    if graph is None:
        raise ValueError("Graph cannot be None")
    
    backend = backend or DuckDBBackend()
    
    # Extract components using OSMnx directly
    nodes_gdf, edges_gdf = ox.graph_to_gdfs(graph)
    
    if nodes_gdf.empty or edges_gdf.empty:
        logger.warning("Empty graph components")
        return {
            'nodes': 0,
            'edges': 0,
            'area_name': area_name,
            'status': 'empty'
        }
    
    # Store components
    prefix = f"{area_name}_" if area_name else ""
    
    try:
        backend.store(nodes_gdf.reset_index(), f"{prefix}nodes", data_type="geodataframe")
        backend.store(edges_gdf.reset_index(), f"{prefix}edges", data_type="geodataframe")
        
        return {
            'nodes': len(nodes_gdf),
            'edges': len(edges_gdf),
            'area_name': area_name,
            'status': 'success'
        }
    except Exception as e:
        logger.error(f"Failed to store network: {e}")
        return {
            'nodes': 0,
            'edges': 0,
            'area_name': area_name,
            'status': 'error',
            'error': str(e)
        }


def store_place_network(place: str, backend: StorageBackend = None, area_name: str = None, 
                       network_type: str = "walk", **kwargs) -> Dict[str, Any]:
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
            return {
                'nodes': 0,
                'edges': 0,
                'area_name': area_name,
                'status': 'no_data'
            }
        
        # Store the network
        return store_network(graph, backend, area_name)
        
    except Exception as e:
        logger.error(f"Failed to download/store place network for {place}: {e}")
        return {
            'nodes': 0,
            'edges': 0,
            'area_name': area_name,
            'status': 'error',
            'error': str(e)
        }


def load_nxgraph(type: str = None, schema: str = None, backend: StorageBackend = None, 
                 crs: str = None) -> nx.MultiDiGraph:
    """Load graph from storage backend into NetworkX format."""
    try:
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
        
        # Add nodes
        for _, node_row in nodes_df.iterrows():
            node_id = node_row.get('osmid', node_row.name)
            node_data = {}
            
            # Add coordinates if available
            for coord_col in ['y', 'x', 'lat', 'lon']:
                if coord_col in node_row and pd.notna(node_row[coord_col]):
                    node_data[coord_col] = float(node_row[coord_col])
            
            G.add_node(node_id, **node_data)
        
        # Add edges
        for _, edge_row in edges_df.iterrows():
            u = edge_row.get('u')
            v = edge_row.get('v')
            key = edge_row.get('key', 0)
            
            if u is not None and v is not None:
                edge_data = {}
                
                # Add edge attributes
                for col in ['osmid', 'oneway', 'length']:
                    if col in edge_row and pd.notna(edge_row[col]):
                        if col == 'length':
                            edge_data[col] = float(edge_row[col])
                        elif col == 'oneway':
                            edge_data[col] = bool(edge_row[col])
                        else:
                            edge_data[col] = str(edge_row[col])
                
                G.add_edge(u, v, key=key, **edge_data)
        
        # Attempt to set CRS on the graph for downstream IO functions (e.g., OSMnx XML writer)
        try:
            # 1) Explicit override via function parameter
            if crs:
                G.graph['crs'] = crs
                return G

            detected_crs = None

            # Prefer CRS coming directly from restored GeoDataFrames
            if hasattr(nodes_df, 'crs') and getattr(nodes_df, 'crs', None):
                detected_crs = str(nodes_df.crs)
            elif hasattr(edges_df, 'crs') and getattr(edges_df, 'crs', None):
                detected_crs = str(edges_df.crs)

            # Fallback: read from stored metadata (including spatial_metadata.original_crs)
            if detected_crs is None and hasattr(backend, 'get_info'):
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
                    metadata = info.get('metadata') if isinstance(info, dict) else None
                    if isinstance(metadata, dict):
                        detected_crs = metadata.get('crs')
                        if not detected_crs:
                            spatial_meta = metadata.get('spatial_metadata')
                            if isinstance(spatial_meta, dict):
                                detected_crs = spatial_meta.get('original_crs')
                    if detected_crs:
                        break

            # Set if found (no heuristic defaulting)
            if detected_crs:
                G.graph['crs'] = detected_crs
        except Exception as e:
            logger.debug(f"Could not determine/set CRS for loaded graph: {e}")

        return G
        
    except Exception as e:
        logger.error(f"Error loading graph from storage: {e}")
        return nx.MultiDiGraph()


def load_pygraph(type: str = None, schema: str = None, backend: StorageBackend = None) -> rx.PyGraph:
    """Load graph from storage backend into rustworkx format."""
    try:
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
        
        # Build node map
        node_map = {osmid: idx for idx, osmid in enumerate(nodes_df['osmid'])}
        
        # Add node data
        for i, (_, node_row) in enumerate(nodes_df.iterrows()):
            node_data = {'osmid': int(node_row['osmid'])}
            
            # Add coordinates if available
            for coord_col in ['y', 'x', 'lat', 'lon']:
                if coord_col in node_row and pd.notna(node_row[coord_col]):
                    node_data[coord_col] = float(node_row[coord_col])
            
            rw_graph[i] = node_data
        
        # Add edges
        for _, edge_row in edges_df.iterrows():
            source = edge_row['u']
            target = edge_row['v']
            
            if source in node_map and target in node_map:
                edge_data = {}
                
                # Add edge attributes
                for col in ['key', 'osmid', 'oneway', 'length']:
                    if col in edge_row:
                        if col == 'key':
                            edge_data[col] = int(edge_row[col]) if pd.notna(edge_row[col]) else 0
                        elif col == 'length':
                            edge_data[col] = float(edge_row[col]) if pd.notna(edge_row[col]) else 0.0
                        elif col == 'oneway':
                            edge_data[col] = bool(edge_row[col]) if pd.notna(edge_row[col]) else True
                        else:
                            edge_data[col] = str(edge_row[col]) if pd.notna(edge_row[col]) else ''
                
                rw_graph.add_edge(node_map[source], node_map[target], edge_data)
        
        return rw_graph
        
    except Exception as e:
        logger.error(f"Error loading graph from storage: {e}")
        return rx.PyGraph() 


def save_graph(
    graph: nx.MultiDiGraph,
    path: str,
    *,
    format: Optional[str] = None,
    **kwargs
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
        
        format_mapping = {
            '.graphml': 'graphml',
            '.gpkg': 'gpkg',
            '.xml': 'xml'
        }
        format = format_mapping.get(suffix, 'graphml')
    
    # Use OSMnx functions directly
    if format == 'graphml':
        ox.save_graphml(graph, path, **kwargs)
    elif format == 'gpkg':
        ox.save_graph_geopackage(graph, path, **kwargs)
    elif format == 'xml':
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