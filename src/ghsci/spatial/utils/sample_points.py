"""
Sample Points Generation - Efficient Implementation.

Generate sample points along network edges for accessibility analysis.
"""

from __future__ import annotations

import logging

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.geometry import LineString

logger = logging.getLogger(__name__)

# Configuration constants
DEFAULT_SAMPLING_INTERVAL = 100  # meters
MAX_POINTS_PER_EDGE = 1000  # Safety limit


def generate_sample_points(
    edges: gpd.GeoDataFrame,
    sampling_interval: int = DEFAULT_SAMPLING_INTERVAL,
    max_points_per_edge: int | None = None,
) -> gpd.GeoDataFrame:
    """
    Generate sample points along network edges with efficient vectorized operations.

    Args:
        edges: GeoDataFrame with network edges (must have LineString geometries)
        sampling_interval: Distance in meters between sample points
        max_points_per_edge: Maximum points per edge (safety limit)

    Returns:
        GeoDataFrame with sample points and metadata

    Raises:
        ValueError: If invalid parameters, empty input, or no CRS
    """
    # Input validation
    if edges is None or edges.empty:
        raise ValueError("edges cannot be None or empty")

    if sampling_interval <= 0:
        raise ValueError("sampling_interval must be positive")

    if edges.crs is None:
        raise ValueError(
            "Edges must have a CRS specified for accurate length calculations"
        )

    if max_points_per_edge is None:
        max_points_per_edge = MAX_POINTS_PER_EDGE

    logger.info(f"Generating sample points with interval {sampling_interval}m")

    # Filter valid geometries and handle CRS
    valid_mask = (
        (edges.geometry.notna())
        & (~edges.geometry.is_empty)
        & (edges.geometry.geom_type == "LineString")
    )

    valid_edges = edges[valid_mask].copy()

    if valid_edges.empty:
        logger.warning("No valid LineString geometries found")
        return _create_empty_result(edges.crs)

    # Project to UTM if needed for accurate length calculations
    original_crs = valid_edges.crs
    if not original_crs.is_projected:
        try:
            utm_crs = str(valid_edges.estimate_utm_crs())
            valid_edges = valid_edges.to_crs(utm_crs)
            logger.info(
                f"Projected from {original_crs} to {utm_crs} for accurate length calculations"
            )
        except Exception as e:
            raise ValueError(f"Failed to project to projected CRS: {e}")

    # Generate points
    result = _generate_points(valid_edges, sampling_interval, max_points_per_edge)

    # Transform back to original CRS if needed
    if result.crs != original_crs:
        result = result.to_crs(original_crs)

    logger.info(f"Generated {len(result)} sample points from {len(edges)} edges")
    return result


def _generate_points(
    edges: gpd.GeoDataFrame, sampling_interval: int, max_points_per_edge: int
) -> gpd.GeoDataFrame:
    """Generate points using vectorized operations."""
    if edges.empty:
        return _create_empty_result(edges.crs)

    # Calculate lengths and filter valid edges
    lengths = edges.geometry.length.values
    valid_mask = np.isfinite(lengths) & (lengths > 0)
    valid_edges = edges[valid_mask].copy()
    valid_lengths = lengths[valid_mask]

    if valid_edges.empty:
        return _create_empty_result(edges.crs)

    # Extract node IDs if available (MultiIndex)
    has_node_ids = isinstance(valid_edges.index, pd.MultiIndex)

    # Generate all points and metadata
    all_points = []
    all_metadata = []

    for idx, (edge_idx, edge) in enumerate(valid_edges.iterrows()):
        length = valid_lengths[idx]
        num_points = min(
            max(1, int(length // sampling_interval) + 1), max_points_per_edge
        )
        distances = np.linspace(0, length, num_points)

        # Generate points
        points = [
            edge.geometry.interpolate(d / length, normalized=True) for d in distances
        ]

        # Extract node IDs
        if has_node_ids:
            if len(edge_idx) == 2:
                n1, n2 = edge_idx
            elif len(edge_idx) == 3:
                n1, n2, _ = edge_idx  # OSMnx has (u, v, key)
            else:
                n1, n2 = None, None
        else:
            n1, n2 = None, None

        # Calculate metadata
        n1_distances = distances
        n2_distances = length - distances
        min_distances = np.minimum(n1_distances, n2_distances)

        all_points.extend(points)
        all_metadata.append(
            {
                "edge_id": idx,
                "metres": distances,
                "n1": n1,
                "n2": n2,
                "n1_distance": n1_distances,
                "n2_distance": n2_distances,
                "min_distance_to_endpoint": min_distances,
            }
        )

    if not all_points:
        return _create_empty_result(edges.crs)

    # Combine results efficiently
    total_points = len(all_points)
    point_ids = np.arange(total_points)

    # Pre-allocate arrays
    edge_ids = np.empty(total_points, dtype=object)
    metres = np.empty(total_points, dtype=float)
    n1_values = np.empty(total_points, dtype=object)
    n2_values = np.empty(total_points, dtype=object)
    n1_distances = np.empty(total_points, dtype=float)
    n2_distances = np.empty(total_points, dtype=float)
    min_distances = np.empty(total_points, dtype=float)

    # Fill arrays
    start_idx = 0
    for metadata in all_metadata:
        num_points = len(metadata["metres"])
        end_idx = start_idx + num_points

        edge_ids[start_idx:end_idx] = metadata["edge_id"]
        metres[start_idx:end_idx] = metadata["metres"]
        n1_values[start_idx:end_idx] = metadata["n1"]
        n2_values[start_idx:end_idx] = metadata["n2"]
        n1_distances[start_idx:end_idx] = metadata["n1_distance"]
        n2_distances[start_idx:end_idx] = metadata["n2_distance"]
        min_distances[start_idx:end_idx] = metadata["min_distance_to_endpoint"]

        start_idx = end_idx

    return gpd.GeoDataFrame(
        {
            "point_id": point_ids,
            "edge_id": edge_ids,
            "metres": metres,
            "n1": n1_values,
            "n2": n2_values,
            "n1_distance": n1_distances,
            "n2_distance": n2_distances,
            "min_distance_to_endpoint": min_distances,
            "geometry": all_points,
        },
        crs=edges.crs,
    )


def _create_empty_result(crs) -> gpd.GeoDataFrame:
    """Create empty result GeoDataFrame with correct schema."""
    return gpd.GeoDataFrame(
        {
            "point_id": [],
            "edge_id": [],
            "metres": [],
            "n1": [],
            "n2": [],
            "n1_distance": [],
            "n2_distance": [],
            "min_distance_to_endpoint": [],
            "geometry": [],
        },
        crs=crs,
    )


# Public API
__all__ = ["generate_sample_points", "DEFAULT_SAMPLING_INTERVAL", "MAX_POINTS_PER_EDGE"]
