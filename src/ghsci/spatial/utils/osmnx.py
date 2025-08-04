"""
OSMnx utilities for network analysis.

Simple, focused functions for common OSMnx operations with a modular, chainable approach.
"""

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

import geopandas as gpd
import networkx as nx
import osmnx as ox
import pandas as pd
import rustworkx as rx
import numpy as np

from ghsci.settings import config
from ghsci.spatial.datasources import load
from ghsci.spatial.storage.backends import DuckDBBackend, StorageBackend

logger = logging.getLogger(__name__)

# Configuration constants
DEFAULT_TOLERANCE = 12.0  # meters
DEFAULT_NETWORK_TYPE = "walk"
DEFAULT_CENTRALITY_MEASURES = ['degree', 'betweenness']
MAX_EIGENVECTOR_ITERATIONS = 1000
CENTRALITY_THRESHOLD = 0.1


def consolidate_intersections(graph: nx.MultiDiGraph, tolerance: float = DEFAULT_TOLERANCE, **kwargs) -> gpd.GeoDataFrame:
    """Consolidate network intersections."""
    if not isinstance(graph, nx.MultiDiGraph):
        raise TypeError("Graph must be a NetworkX MultiDiGraph")
    if tolerance <= 0:
        raise ValueError("Tolerance must be positive")
    if not graph.nodes():
        return gpd.GeoDataFrame(columns=['geometry'])
    
    try:
        intersections = ox.consolidate_intersections(graph, tolerance=tolerance, **kwargs)
        if len(intersections) == 0:
            return gpd.GeoDataFrame(columns=['geometry'])
        return gpd.GeoDataFrame(intersections, columns=['geometry']).set_geometry('geometry')
    except Exception:
        return gpd.GeoDataFrame(columns=['geometry'])


def extract_components(graph: nx.MultiDiGraph) -> Tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Extract network nodes and edges as GeoDataFrames."""
    if not graph.nodes():
        return gpd.GeoDataFrame(), gpd.GeoDataFrame()
    
    nodes_gdf, edges_gdf = ox.graph_to_gdfs(graph)
    return nodes_gdf, edges_gdf


def analyze_connectivity(graph: nx.MultiDiGraph, tolerance: float = DEFAULT_TOLERANCE) -> Dict[str, Any]:
    """Analyze network connectivity metrics."""
    if not graph.nodes():
        return {
            'total_intersections': 0,
            'intersection_density': 0,
            'network_density': 0,
            'connectivity_ratio': 0,
            'basic_stats': {},
            'intersections': gpd.GeoDataFrame()
        }
    
    basic_stats = ox.basic_stats(graph)
    intersections = consolidate_intersections(graph, tolerance=tolerance)
    
    total_intersections = len(intersections)
    street_density = basic_stats.get('street_density_km', 0)
    
    return {
        'total_intersections': total_intersections,
        'intersection_density': total_intersections / street_density if street_density > 0 else 0,
        'network_density': street_density,
        'connectivity_ratio': basic_stats.get('intersection_density', 0),
        'basic_stats': basic_stats,
        'intersections': intersections
    }


def store_network(graph: nx.MultiDiGraph, backend: StorageBackend = None, 
                 area_name: str = None) -> Dict[str, Any]:
    """Store OSMnx network in storage backend."""
    if graph is None:
        raise ValueError("Graph cannot be None")
    
    backend = backend or DuckDBBackend()
    
    # Extract components
    nodes_gdf, edges_gdf = extract_components(graph)
    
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
        graph = load_osmnx_graph(place, network_type=network_type, **kwargs)
        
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