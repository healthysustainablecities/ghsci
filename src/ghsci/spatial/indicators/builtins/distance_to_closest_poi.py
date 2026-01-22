from __future__ import annotations

from typing import Any

from ghsci.api.models import (
    DataType,
    LayerSource,
    LayerSourceType,
    LayerSpec,
    ParameterSchema,
)
from ghsci.spatial.indicators.registry import indicator
from ghsci.spatial.region.RegionFactory import RegionFactory
from ghsci.spatial.utils.pois import extract_pois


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
        "population": LayerSpec(
            name="population",
            data_type=DataType.VECTOR,
            crs="EPSG:4326",
            description="Population data",
        ),
        # "pois": LayerSpec(
        #     name="pois",
        #     data_type=DataType.VECTOR,
        #     crs="EPSG:4326",
        # ),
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
                "shop": [
                    "supermarket",
                    "grocery",
                    "bakery",
                    "pastry",
                    "butcher",
                    "seafood",
                    "fishmonger",
                    "greengrocer",
                    "fruit",
                    "fruits",
                    "vegetables",
                    "deli",
                    "cheese",
                    "marketplace",
                    "market",
                ],
                "supermarket": [None],
                "amenity": [
                    "supermarket",
                    "marketplace",
                    "market",
                    "market_place",
                    "public_market",
                ],
                "building": ["supermarket"],
                "name": ["Tortillería"],
            },
        ),
    },
    category="Accessibility",
    tags=["sample points", "distance", "POI", "pedestrian", "access"],
    output_type=DataType.VECTOR,
    output_format="geojson",
)
def compute_distance_to_closest_poi_for_sample_points(
    layers: dict[str, Any],
    ctx: Any,
    **kwargs: Any,
) -> Any:
    """Compute distance to closest point of interest (POI) for sample points.

    Within an optionally specified cut-off threshold distance (else, within 1000 meters).

    Parameters (via **kwargs, validated by registry before invocation):
        cutoff_threshold (number, default=1000): Cutoff threshold (meters) to evaluate distances to nearest POI.
        poi_name (string): Name of the point of interest to analyse.
        poi_definition (dict): Definition of points of interest to analysed.

    Note:
        This indicator is a work-in-progress. Currently returns the population layer
        as a placeholder. Network-based distance computation to be implemented.
    """
    sample_points = ctx.sample_points

    if sample_points is None or sample_points.empty:
        raise ValueError("No sample points available in the region")

    user_config = ctx.run_context.get("user_config", {})
    region_obj = RegionFactory.from_settings(
        user_config.get("region", {}), base_dir=None
    )

    poi_definition = kwargs.get("poi_definition", {})
    pois_gdf = extract_pois(region=region_obj, tags=poi_definition, as_points=True)
    if pois_gdf.empty:
        raise ValueError("No POIs available in the region")

    population_layer = layers.get("population", {}).as_object()
    network_layer = layers.get("network_pedestrian", {}).as_object()  # noqa: F841

    # TODO: Implement network-based distance computation from sample_points to pois_gdf
    # using network_layer for routing

    return population_layer
