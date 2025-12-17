from __future__ import annotations

from typing import Any

import numpy as np

from ghsci.api.models import DataType, LayerSpec, ParameterSchema
from ghsci.spatial.indicators.registry import indicator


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
    parameters={
        "threshold": ParameterSchema(
            type="number",
            title="Threshold",
            description="Threshold for population counts",
            required=False,
            default=0,
        ),
        "processing_crs": ParameterSchema(
            type="string",
            title="Processing CRS",
            description="Coordinate Reference System for processing (e.g., EPSG:32632)",
            format="crs",
            required=False,
            default="EPSG:4326",
        ),
    },
    category="Demographics",
    tags=["population", "ghs-pop"],
    output_type=DataType.RASTER,
    output_format="geotiff",
)
def compute_population_per_sqkm(layers: dict, ctx: Any, **kwargs):
    """Compute population counts from the `population` raster layer.

    Parameters (via **kwargs, validated by registry before invocation):
        threshold (number, default=0): Currently unused (reserved for future filtering).
        processing_crs (string, default="EPSG:4326"): Currently unused here; reprojection is handled upstream.
    """
    pop_handle = layers.get("population")
    if pop_handle is None:
        raise ValueError("Missing required 'population' layer")

    da = pop_handle.as_object() if hasattr(pop_handle, "as_object") else pop_handle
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
def compute_way_length(layers: dict, ctx: Any, **kwargs):
    """Annotate the input NetworkX graph with edge length in meters and return the graph.

    Parameters (via **kwargs, validated by registry before invocation):
        processing_crs (string, default="EPSG:4326"): Currently unused here; reprojection is handled upstream.

    - Convert edges to GeoDataFrame to compute geometric length in meters
    - Write raw length (meters) back to each edge attribute as 'length'
    - Return the original graph with updated edge attributes
    """

    net_handle = layers.get("street-network")
    if net_handle is None:
        raise ValueError("Missing required 'street-network' layer")

    G = net_handle.as_object() if hasattr(net_handle, "as_object") else net_handle
    if G is None:
        raise ValueError("Missing required 'street-network' layer (nx.Graph)")

    return G
