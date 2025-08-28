from __future__ import annotations

from typing import Any, Dict

from ghsci.spatial.indicators.registry import indicator, LayerSpec, DataType
from ghsci.api.models import ParameterSchema
import numpy as np
import logging
from rasterio.enums import Resampling

logger = logging.getLogger(__name__)

@indicator(
    id="population_per_sqkm",
    name="Population per sqkm",
    description="Population density per square kilometer.",
    input_layers={
        "population": LayerSpec(
            name="population",
            data_type=DataType.RASTER,
            crs="EPSG:4326",
            description="GHS-POP raster layer"
        )
    },
    parameters = {
        "processing_crs": ParameterSchema(
            type="string",
            title="Processing CRS",
            description="Coordinate Reference System for processing (e.g., EPSG:32632)",
            format="crs",
            required=False,
            default="EPSG:4326"
        )
    },
    output_type=DataType.RASTER,
    output_format="geotiff",
)
def compute_population_per_sqkm(layers: dict, **kwargs):
    da = layers.get("population")
    if da is None:
        raise ValueError("Missing required 'population' layer (xarray.DataArray)")
    
    src_crs = da.rio.crs
    projected_crs = da.rio.estimate_utm_crs()
    
    if projected_crs is not None and str(src_crs) != str(projected_crs):
        da_proj = da.rio.reproject(projected_crs, resampling=Resampling.sum)
        logger.info(f"Reprojected counts from {src_crs} to UTM {projected_crs} (sum resampling)")
    else:
        da_proj = da
    x_res, y_res = da_proj.rio.resolution()
    cell_area_km2 = abs(x_res) * abs(y_res) / 1_000_000.0
    if not np.isfinite(cell_area_km2) or cell_area_km2 <= 0:
        raise ValueError(f"Invalid pixel area from resolution ({x_res}, {y_res})")
    per_sqkm_proj = da_proj.astype(np.float32).fillna(0.0) / cell_area_km2
    if projected_crs is not None and str(src_crs) != str(projected_crs):
        per_sqkm = per_sqkm_proj.rio.reproject(src_crs, resampling=Resampling.bilinear)
        per_sqkm = per_sqkm.where(per_sqkm >= 0, 0)
    else:
        per_sqkm = per_sqkm_proj
    per_sqkm.name = "population_per_sqkm"
    per_sqkm.attrs["units"] = "people/km^2"
    return per_sqkm





@indicator(
    id="way_length",
    name="Way length (m)",
    description="Length of OSM ways.",
    input_layers={
        "street-network": LayerSpec(
            name="street-network",
            data_type=DataType.NETWORK,
            crs="EPSG:4326",
            description="OSM walk network"
        )
    },
    parameters={
        "processing_crs": ParameterSchema(
            type="string",
            title="Processing CRS",
            description="Coordinate Reference System for processing (e.g., EPSG:32632)",
            format="crs",
            required=False,
            default="EPSG:4326"
        )
    },
    output_type=DataType.NETWORK,
    output_format="geopackage",
)
def compute_way_length(layers: dict, **kwargs):
    """Annotate the input NetworkX graph with edge length in meters and return the graph.

    - Convert edges to GeoDataFrame to compute geometric length in meters
    - Write raw length (meters) back to each edge attribute as 'length'
    - Return the original graph with updated edge attributes
    """

    G = layers.get("street-network")
    if G is None:
        raise ValueError("Missing required 'street-network' layer (nx.Graph)")

    import osmnx as ox

    # Extract edges with identifiers for mapping back (u, v, key)
    edges = ox.graph_to_gdfs(G, nodes=False, edges=True)
    if edges.empty:
        return G

    # Ensure CRS on edges GeoDataFrame
    src_crs = edges.crs or G.graph.get("crs") or "EPSG:4326"
    if edges.crs is None:
        try:
            edges.set_crs(src_crs, inplace=True, allow_override=True)
        except Exception:
            pass

    # Project to UTM/metric CRS to compute length accurately
    try:
        utm = edges.estimate_utm_crs()
        edges_m = edges.to_crs(utm) if utm is not None else edges
    except Exception:
        edges_m = edges

    # Compute length in meters (raw)
    length_m = edges_m.geometry.length.astype("float64")
    length_m = np.where(np.isfinite(length_m), length_m, 0.0)

    # Map normalized length back to graph edges using (u, v, key) index
    # Ensure the index contains u, v, key; if reset, get from columns
    if {"u", "v", "key"}.issubset(edges.columns):
        uvk_iter = zip(edges["u"].to_numpy(), edges["v"].to_numpy(), edges["key"].to_numpy(), length_m)
    else:
        # If index is MultiIndex (u,v,key)
        uvk_iter = ((idx[0], idx[1], idx[2] if len(idx) > 2 else 0, val) for idx, val in zip(edges.index, length_m))

    for u, v, k, ln in uvk_iter:
        try:
            G[u][v][k]["length"] = float(ln)
        except Exception:
            try:
                G[u][v]["length"] = float(ln)
            except Exception:
                continue

    return G
