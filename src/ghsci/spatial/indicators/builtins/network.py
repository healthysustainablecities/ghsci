from __future__ import annotations
from typing import Any, Dict
import logging

from ghsci.spatial.indicators.registry import indicator, LayerSpec, DataType
from ghsci.spatial.params import GridOptions, NetworkOptions
from ghsci.spatial.utils.geometry import normalize_boundary_from_kwargs
from ghsci.spatial.utils.raster import rasterize_points_to_counts

logger = logging.getLogger(__name__)


def get_intersections_from_graph(G, consolidation_tolerance_m: int = 15):
    """Return a GeoDataFrame of intersection nodes from an OSMnx graph.

    Steps:
    - Project the graph to a metric CRS for meter-based tolerance.
    - Consolidate nearby nodes into intersections using `consolidation_tolerance_m`.
    - Compute `intersection_count` and select nodes with count >= 1.
    - Reproject result back to the input graph's CRS if available.
    - On any error, return an empty GeoDataFrame with the input CRS (or WGS84 fallback).
    """
    # Early exit for empty graphs
    if not G or len(G) == 0:
        import geopandas as gpd
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs="EPSG:4326")
    
    orig_crs = None
    try:
        orig_crs = G.graph.get("crs", None)
        import geopandas as gpd
        import osmnx as ox
        import pandas as pd
        from osmnx.simplification import consolidate_intersections

        # Project to metric CRS and consolidate intersections
        G_proj = ox.project_graph(G)
        Gc = consolidate_intersections(G_proj, tolerance=consolidation_tolerance_m, rebuild_graph=True)
        # Prefer street-degree based detection (robust across OSMnx versions)
        # Use OSMnx's count_streets_per_node (dict mapping node_id->int)
        spn = ox.stats.count_streets_per_node(Gc)
        spn_series = pd.Series(spn, name="streets_per_node")
        nodes_gdf = ox.graph_to_gdfs(Gc, edges=False)
        nodes_gdf = nodes_gdf.join(spn_series, how="left")
        nodes_gdf["streets_per_node"] = nodes_gdf["streets_per_node"].fillna(0)
        # Intersections: nodes with at least 3 incident streets
        intersections = nodes_gdf.loc[nodes_gdf["streets_per_node"] >= 3].copy()
        # ensure geometry column exists and CRS is set
        if intersections.geometry is None:
            intersections = intersections.set_geometry(nodes_gdf.geometry.name)
        # Return in the same CRS as the input graph when known
        if orig_crs is not None and intersections.crs is not None and str(intersections.crs) != str(orig_crs):
            intersections = intersections.to_crs(orig_crs)
        elif orig_crs is not None and intersections.crs is None:
            intersections = intersections.set_crs(orig_crs)
        return intersections
    except Exception as e:
        logger.warning(f"Error in get_intersections_from_graph: {e}")
        import geopandas as gpd
        return gpd.GeoDataFrame({"geometry": []}, geometry="geometry", crs=(orig_crs or "EPSG:4326"))


# NEW: Best practice indicator registration
@indicator(
    id="intersections_per_cell",
    name="Intersections per cell",
    description="Intersection count per unit cell.",
    input_layers={
        "graph": LayerSpec(
            name="graph",
            data_type=DataType.NETWORK,
            crs="EPSG:4326",
            description="OSMnx networkx graph layer"
        )
    },
    parameters={"cell_size_m": GridOptions().cell_size_m},
    output_type=DataType.RASTER,
    output_format="geotiff",
)
def compute_intersections_count(layers: dict, **kwargs):
    import osmnx as ox
    from ghsci.spatial.indicators.spatial_units import create_raster_units
    logger.info("intersections_per_sqkm: start")
    G = layers.get("graph")
    if G is None:
        logger.error("intersections_per_sqkm: missing required 'graph' layer")
        raise ValueError("Graph layer is required for intersections_per_sqkm indicator")
    try:
        boundary = normalize_boundary_from_kwargs(**kwargs)
        bounds, crs = boundary.bounds, boundary.crs
        logger.debug("intersections_per_sqkm: using provided boundary bounds=%s crs=%s", bounds, crs)
    except ValueError:
        nodes = ox.graph_to_gdfs(G, edges=False)
        bounds, crs = nodes.total_bounds, G.graph.get("crs", "EPSG:4326")
        logger.debug("intersections_per_sqkm: derived bounds from graph nodes bounds=%s crs=%s", bounds, crs)
    cell_size_m = kwargs.get("cell_size_m", GridOptions().cell_size_m)
    tol_m = kwargs.get("consolidation_tolerance_m", 5)
    logger.info("intersections_per_sqkm: parameters cell_size_m=%s consolidation_tolerance_m=%s", cell_size_m, tol_m)
    intersections = get_intersections_from_graph(G, consolidation_tolerance_m=tol_m)
    try:
        n_intersections = len(intersections)
    except Exception:
        n_intersections = getattr(intersections, "shape", [0])[0] if hasattr(intersections, "shape") else 0
    logger.info("intersections_per_sqkm: found %d intersections", n_intersections)
    raster = create_raster_units(bounds, cell_size_m, crs=crs, fill_value=0.0)
    logger.debug("intersections_per_sqkm: raster grid created shape=%s", getattr(raster, "shape", None))
    points_per_cell = rasterize_points_to_counts(raster, intersections)
    logger.info("intersections_per_sqkm: rasterization complete shape=%s", getattr(points_per_cell, "shape", None))
    return points_per_cell
