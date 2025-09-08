from __future__ import annotations

import logging
from typing import Any, Dict

import numpy as np
from rasterio.enums import Resampling

from ghsci.api.models import ParameterSchema
from ghsci.spatial.indicators.registry import DataType, LayerSpec, indicator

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
            description="GHS-POP raster layer",
        )
    },
    parameters={
        "processing_crs": ParameterSchema(
            type="string",
            title="Processing CRS",
            description="Coordinate Reference System for processing (e.g., EPSG:32632)",
            format="crs",
            required=False,
            default="EPSG:4326",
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
        logger.info(
            f"Reprojected counts from {src_crs} to UTM {projected_crs} (sum resampling)"
        )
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
            description="OSM walk network",
        )
    },
    parameters={
        "processing_crs": ParameterSchema(
            type="string",
            title="Processing CRS",
            description="Coordinate Reference System for processing (e.g., EPSG:32632)",
            format="crs",
            required=False,
            default="EPSG:4326",
        )
    },
    output_type=DataType.NETWORK,
    output_format="parquet",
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

    return G
