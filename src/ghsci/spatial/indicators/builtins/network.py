"""Network-based indicators.

This module contains indicators that operate on network layers (NetworkX graphs).
"""

from __future__ import annotations

from typing import Any

from ghsci.api.models import DataType, LayerSpec, ParameterSchema
from ghsci.spatial.indicators.context import IndicatorContext
from ghsci.spatial.indicators.registry import indicator


@indicator(
    id="network_statistics",
    name="Network Statistics",
    description=(
        "Computes basic statistics for a network layer including node count, "
        "edge count, and connectivity metrics. "
        "Network layer parameters (network_type, region, etc.) are specified "
        "in the LayerSource.query when making the request, or in the network "
        "section of the config.yaml file."
    ),
    input_layers={
        "network": LayerSpec(
            name="network",
            data_type=DataType.NETWORK,
            crs="EPSG:4326",
            description=(
                "Network layer (NetworkX graph). Network parameters are specified "
                "in LayerSource.query: network_type ('walk', 'bike', or 'drive'), "
                "place (place name), bounds+crs (bounding box), or geometry (GeoJSON). "
                "These can be set in config.yaml under the 'network' section or "
                "directly in the API request's LayerSource.query field."
            ),
        )
    },
    parameters={
        "include_connectivity": ParameterSchema(
            type="boolean",
            title="Include Connectivity Metrics",
            description="Whether to compute connectivity metrics (default: True)",
            required=False,
            default=True,
        ),
    },
    category="Network",
    tags=["network", "statistics", "connectivity"],
    output_type=DataType.TABLE,
    output_format="json",
)
def compute_network_statistics(
    layers: dict[str, Any],
    ctx: IndicatorContext,
    include_connectivity: bool = True,
    **kwargs,
) -> dict[str, Any]:
    """Compute basic statistics for a network layer.

    Network layer parameters are specified when creating the request:
    - In config.yaml: Set 'network.network_type' ('walk', 'bike', or 'drive')
    - In API request: Set LayerSource.query['network_type']
    - Region is specified via 'place', 'bounds'+'crs', 'geometry', or 'region' in query

    Parameters:
        layers: Dictionary of input layers
        ctx: Indicator context
        include_connectivity: Whether to compute connectivity metrics
        **kwargs: Additional parameters

    Returns:
        Dictionary containing network statistics and metadata about the network
    """
    network_handle = layers.get("network")
    if network_handle is None:
        raise ValueError("Missing required 'network' layer")

    G = (
        network_handle.as_object()
        if hasattr(network_handle, "as_object")
        else network_handle
    )
    if G is None:
        raise ValueError("Missing required 'network' layer (NetworkX graph)")

    # Access network layer parameters that were used to load the network
    # These can be accessed from:
    # 1. LayerHandle.source.query (the original query parameters)
    # 2. NetworkX graph metadata (G.graph.get("metadata", {}))
    network_metadata = {}
    query_params = {}

    # Try to get query parameters from the layer source
    if hasattr(network_handle, "source") and hasattr(network_handle.source, "query"):
        query_params = network_handle.source.query or {}

    # Try to get metadata from the NetworkX graph
    if hasattr(G, "graph") and isinstance(G.graph, dict):
        network_metadata = G.graph.get("metadata", {})

    # Basic statistics
    num_nodes = G.number_of_nodes()
    num_edges = G.number_of_edges()

    stats = {
        "num_nodes": int(num_nodes),
        "num_edges": int(num_edges),
    }

    # Include network parameters if available (shows what parameters were used)
    # Priority: query_params (from LayerSource) > network_metadata (from graph)
    network_params = {}
    if query_params:
        network_params = {
            "network_type": query_params.get("network_type"),
            "place": query_params.get("place"),
            "bounds": query_params.get("bounds"),
            "crs": query_params.get("crs"),
        }
    elif network_metadata:
        params = network_metadata.get("parameters", {})
        if params:
            network_params = {
                "network_type": params.get("network_type"),
                "place": params.get("place"),
                "bounds": params.get("bounds"),
            }

    if network_params and any(network_params.values()):
        stats["network_parameters"] = {
            k: v for k, v in network_params.items() if v is not None
        }

    # Connectivity metrics (if requested and graph is not empty)
    if include_connectivity and num_nodes > 0:
        try:
            import networkx as nx

            # Check if graph is directed
            is_directed = G.is_directed()

            # Number of connected components
            if is_directed:
                num_components = nx.number_strongly_connected_components(G)
                # Weakly connected components for directed graphs
                num_weak_components = nx.number_weakly_connected_components(G)
                stats["num_strongly_connected_components"] = int(num_components)
                stats["num_weakly_connected_components"] = int(num_weak_components)
            else:
                num_components = nx.number_connected_components(G)
                stats["num_connected_components"] = int(num_components)

            # Average degree
            if num_nodes > 0:
                total_degree = sum(dict(G.degree()).values())
                avg_degree = total_degree / num_nodes
                stats["average_degree"] = float(avg_degree)

            # Density
            if is_directed:
                max_edges = num_nodes * (num_nodes - 1)
            else:
                max_edges = num_nodes * (num_nodes - 1) / 2

            if max_edges > 0:
                density = num_edges / max_edges
                stats["density"] = float(density)

            stats["is_directed"] = is_directed

        except ImportError:
            # NetworkX not available, skip connectivity metrics
            pass
        except Exception as e:
            # If connectivity computation fails, just log and continue
            stats["connectivity_error"] = str(e)

    return stats
