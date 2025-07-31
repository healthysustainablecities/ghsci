"""
OSMnx utilities for network analysis.

Simple, focused functions for common OSMnx operations.
"""

import logging
from typing import Any, Dict

import geopandas as gpd
import networkx as nx
import osmnx as ox

from ghsci.spatial.storage.backends import DuckDBBackend, StorageBackend
from ghsci.spatial.utils.spatial_projections import get_optimal_crs
from ghsci.settings import config

logger = logging.getLogger(__name__)


def _generate_area_name(name: str) -> str:
    """Generate database-safe area name from human-readable name."""
    return name.replace(", ", "_").replace(" ", "_").lower()


def consolidate_intersections(graph: nx.MultiDiGraph, tolerance: float = 12.0, **kwargs) -> gpd.GeoDataFrame:
    """Consolidate network intersections with automatic CRS handling."""

    optimal_crs = get_optimal_crs(graph, "distance")
    original_crs = str(graph.graph.get('crs', 'EPSG:4326'))
    
    if optimal_crs != original_crs:
        projected_graph = ox.project_graph(graph, to_crs=optimal_crs)
        intersections = ox.consolidate_intersections(projected_graph, tolerance=tolerance, **kwargs)
        gdf = gpd.GeoDataFrame(intersections, columns=['geometry'])
        return gdf.set_crs(optimal_crs).to_crs(original_crs)
    else:
        intersections = ox.consolidate_intersections(graph, tolerance=tolerance, **kwargs)
        gdf = gpd.GeoDataFrame(intersections, columns=['geometry'])
        return gdf.set_crs(original_crs) if original_crs != 'EPSG:4326' else gdf


def extract_components(graph: nx.MultiDiGraph, include_intersections: bool = True, tolerance: float = 12.0) -> Dict[str, Any]:
    """Extract network components (nodes, edges, intersections)."""
    nodes_gdf, edges_gdf = ox.graph_to_gdfs(graph)
    
    result = {
        'nodes': nodes_gdf,
        'edges': edges_gdf,
        'stats': ox.basic_stats(graph)
    }
    
    if include_intersections:
        result['intersections'] = consolidate_intersections(graph, tolerance=tolerance)
    
    return result


def analyze_connectivity(graph: nx.MultiDiGraph, tolerance: float = 12.0) -> Dict[str, Any]:
    """Analyze network connectivity metrics."""
    basic_stats = ox.basic_stats(graph)
    intersections = consolidate_intersections(graph, tolerance=tolerance)
    
    total_intersections = len(intersections)
    street_density = basic_stats.get('street_density_km', 0)
    
    return {
        'total_intersections': total_intersections,
        'intersection_density': total_intersections / street_density if street_density > 0 else 0,
        'network_density': street_density,
        'connectivity_ratio': basic_stats.get('intersection_density', 0),
        'basic_stats': basic_stats
    }


def _store_network_components(components: Dict[str, Any], backend: StorageBackend, 
                            area_name: str, include_intersections: bool = True) -> Dict[str, Any]:
    """Internal helper to store network components with consistent format."""
    
    # Store components
    backend.store(components['nodes'], f"{area_name}_nodes")
    backend.store(components['edges'], f"{area_name}_edges")
    
    stored_tables = {
        'nodes': f"{area_name}_nodes",
        'edges': f"{area_name}_edges"
    }
    
    if include_intersections and 'intersections' in components:
        backend.store(components['intersections'], f"{area_name}_intersections")
        stored_tables['intersections'] = f"{area_name}_intersections"
    
    # Calculate totals
    total_nodes = len(components['nodes'])
    total_edges = len(components['edges'])
    total_intersections = len(components.get('intersections', []))
    
    return {
        'tables': stored_tables,
        'summary': {
            'total_nodes': total_nodes,
            'total_edges': total_edges,
            'total_intersections': total_intersections,
            'area_name': area_name,
            'status': 'Success'
        }
    }


def store_network(graph: nx.MultiDiGraph, backend: StorageBackend = None, area_name: str = None, 
                 include_intersections: bool = True, 
                 tolerance: float = 12.0) -> Dict[str, Any]:
    """Store network components in database.
    
    Args:
        graph: NetworkX graph to store
        backend: Storage backend (defaults to DuckDBBackend)
        area_name: Base name for stored tables (auto-generated from graph_name if None)
        graph_name: Name for the graph (used to generate area_name if area_name is None)
        include_intersections: Whether to include intersection analysis
        tolerance: Intersection consolidation tolerance
        
    Returns:
        Dict with storage results and summary
    """
    backend = backend or DuckDBBackend()
    
    # Generate area name if not provided
    if area_name is None:
        area_name = _generate_area_name(config.region)
    
    components = extract_components(graph, include_intersections, tolerance)
    return _store_network_components(components, backend, area_name, include_intersections)


def store_place_network(place: str, backend: StorageBackend = None, area_name: str = None, 
                       network_type: str = "walk", include_intersections: bool = True, 
                       tolerance: float = 12.0, **kwargs) -> Dict[str, Any]:
    """Load network from place and store components.
    
    Args:
        place: Place name (e.g., "Rome, Italy")
        backend: Storage backend (defaults to DuckDBBackend)
        area_name: Base name for stored tables (auto-generated from place if None)
        network_type: OSMnx network type ("walk", "drive", "bike", etc.)
        include_intersections: Whether to include intersection analysis
        tolerance: Intersection consolidation tolerance
        **kwargs: Additional parameters for network loading
        
    Returns:
        Dict with storage results and summary
    """
    from ghsci.spatial.datasources import load
    
    # Load network
    graph = load(place, format="osmnx", network_type=network_type, **kwargs)
    
    # Generate area name if not provided
    if area_name is None:
        area_name = _generate_area_name(place)
    
    # Store using shared logic
    return store_network(graph, backend, area_name, include_intersections, tolerance)


def load_and_analyze(place: str, network_type: str = "walk", tolerance: float = 12.0, **kwargs) -> Dict[str, Any]:
    """Load network and analyze connectivity."""
    from ghsci.spatial.datasources import load
    
    graph = load(place, format="osmnx", network_type=network_type, **kwargs)
    connectivity = analyze_connectivity(graph, tolerance)
    
    return {
        'graph': graph,
        'connectivity': connectivity,
        'intersections': consolidate_intersections(graph, tolerance)
    }    