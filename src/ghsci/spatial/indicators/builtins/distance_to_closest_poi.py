from __future__ import annotations

from typing import Any

import numpy as np

from ghsci.api.models import DataType, LayerSpec, ParameterSchema
from ghsci.spatial.indicators.registry import indicator


@indicator(
    id="distance_to_closest_poi_for_sample_points",
    name="Distance to Closest POI for sample points (m)",
    description="Calculate the distance to the closest point of interest (POI).",
    input_layers={
        "network_pedestrian": LayerSpec(
            name="network_pedestrian",
            data_type=DataType.NETWORK,
            crs="EPSG:4326",
            description="OSM pedestrian network",
        ),
        "sample_points": LayerSpec(
            name="sample_points",
            data_type=DataType.VECTOR,
            crs="EPSG:4326",
            description="Sample points used for analysis",
        )
    },
    parameters={
        "cutoff_threshold": ParameterSchema(
            type="number",
            title="Analysis cutoff threshold distance (m)",
            description="Cutoff threshold (meters) to evaluate distances to nearest POI",
            required=False,
            default=1000,
        ),
        "poi_name": ParameterSchema(
            type="string",
            title="Point of interest name",
            description="Name of the point of interest to analyse",
            required=True,
            default="Fresh food market",
        ),
        "poi_definition": ParameterSchema(
            type="object",
            title="Point of interest definition",
            description="Definition of points of interest to analysed",
            format="dictionary",
            required=True,
            default={
                'shop': ['supermarket', 'grocery', 'bakery', 'pastry', 'butcher', 'seafood', 'fishmonger', 'greengrocer', 'fruit', 'fruits', 'vegetables', 'deli', 'cheese', 'marketplace', 'market'],
                'supermarket': [None],  # if not null then is a supermarket
                'amenity': ['supermarket', 'marketplace', 'market', 'market_place', 'public_market'],
                'building': ['supermarket'],
                'name': ['Tortillería']
            },
        ),
    },
    category="Accessibility",
    tags=["sample points", "distance", "POI", "pedestrian", "access"],
    output_type=DataType.VECTOR,
    output_format="geojson",
)
def compute_distance_to_closest_poi_for_sample_points(layers: dict, ctx: Any, **kwargs):
    """Compute distance to closest point of interest (POI) for sample points, within an optionally specified cut-off threshold distance (else, within 1000 meters).

    Parameters (via **kwargs, validated by registry before invocation):
        cutoff_threshold (number, default=1000): Cutoff threshold (meters) to evaluate distances to nearest POI.
        poi_name (string): Name of the point of interest to analyse.
        poi_definition (dict): Definition of points of interest to analysed.
    """
    access_within_distance = {}
    return access_within_distance

