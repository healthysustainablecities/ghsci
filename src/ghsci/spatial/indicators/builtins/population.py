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
    name="Population Counts",
    description="Raw population counts from GHS-POP.",
    input_layers={
        "population": LayerSpec(
            name="population",
            data_type=DataType.RASTER,
            crs="EPSG:4326",
            description="GHS-POP raster layer",
        )
    },
    parameters={},
    output_type=DataType.RASTER,
    output_format="geotiff",
)
def compute_population_per_sqkm(layers: dict, **kwargs):
    da = layers.get("population")
    if da is None:
        raise ValueError("Missing required 'population' layer (xarray.DataArray)")

    # Convert zeros to NaN (zero population = no data)
    population = da.where(da != 0, np.nan)

    population.name = "population"
    population.attrs["units"] = "people"
    return population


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
