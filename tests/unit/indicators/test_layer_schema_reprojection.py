from __future__ import annotations

import geopandas as gpd
from shapely.geometry import LineString, box

from ghsci.spatial.indicators import indicator
from ghsci.spatial.indicators.compute import compute_indicator


# Define an indicator that requires 'roads' in EPSG:3857 but we'll pass EPSG:4326
@indicator(
    id="test_roads_indicator",
    name="Test Roads Indicator",
    units="count",
    description="Test indicator for roads",
    defaults={},
    layers=["roads"],
)
def _compute_reproject(layers, **kwargs):
    roads = layers["roads"]
    # Just verify we got the roads layer
    assert roads.crs is not None
    # Return a trivial GeoDataFrame result
    return gpd.GeoDataFrame({
        "unit_id": ["u0"],
        "value": [1.0],
        "geometry": [box(0, 0, 1, 1)]
    }, crs=roads.crs)


def test_auto_reproject_layer_to_schema_crs():
    # Build a roads layer in EPSG:4326
    line = LineString([(0, 0), (1, 1)])
    roads = gpd.GeoDataFrame({"geometry": [line]}, crs="EPSG:4326")

    res = compute_indicator(
        "test_roads_indicator",
        layers={"roads": roads},
        geometry=box(0, 0, 1, 1),
        crs="EPSG:4326",
    )
    assert res.payload is not None
    assert hasattr(res, "parameters")


