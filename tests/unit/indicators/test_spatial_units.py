import math
import numpy as np
import geopandas as gpd
from shapely.geometry import box, Polygon

from ghsci.spatial.indicators.spatial_units import (
    create_raster_units,
    raster_to_vector_units,
    create_grid_units,
    create_vector_units,
    raster_from_layer,
)


def test_create_raster_units_geographic_corner_metadata_and_shape():
    bounds = (0.0, 0.0, 0.01, 0.01)
    raster = create_raster_units(bounds, resolution=1000, crs="EPSG:4326", origin="corner")
    assert "x_step" in raster.attrs and "y_step" in raster.attrs and "bounds" in raster.attrs
    x_step = raster.attrs["x_step"]
    y_step = raster.attrs["y_step"]
    # At equator steps differ slightly due to 110574 vs 111320
    assert x_step > 0 and y_step > 0
    assert not math.isclose(x_step, y_step, rel_tol=1e-4)
    xmin, ymin, xmax, ymax = bounds
    nx = int(np.floor((xmax - xmin) / x_step))
    ny = int(np.floor((ymax - ymin) / y_step))
    assert raster.sizes["x"] == nx
    assert raster.sizes["y"] == ny


def test_create_raster_units_geographic_center_coords():
    bounds = (10.0, 45.0, 10.02, 45.02)
    raster = create_raster_units(bounds, resolution=1000, crs="EPSG:4326", origin="center")
    x_step = raster.attrs["x_step"]
    y_step = raster.attrs["y_step"]
    xmin, ymin, xmax, ymax = bounds
    # First coord should be shifted by half step when origin=center
    assert math.isclose(float(raster.x.values[0]), xmin + x_step / 2.0, rel_tol=0, abs_tol=1e-9)
    assert math.isclose(float(raster.y.values[0]), ymin + y_step / 2.0, rel_tol=0, abs_tol=1e-9)


def test_raster_to_vector_units_counts_and_geometry_corner():
    bounds = (0.0, 0.0, 0.01, 0.01)
    raster = create_raster_units(bounds, resolution=500, crs="EPSG:4326", origin="corner")
    gdf = raster_to_vector_units(raster, unit_id_column="unit_id")
    assert len(gdf) == raster.size
    # Check first polygon lower-left corner matches bounds origin approximately
    first_geom = gdf.geometry.iloc[0]
    assert isinstance(first_geom, Polygon)
    minx, miny, maxx, maxy = first_geom.bounds
    assert minx >= bounds[0] - 1e-6 and miny >= bounds[1] - 1e-6


def test_create_grid_units_basic():
    grid = create_grid_units((0, 0, 2, 2), resolution=1.0, crs="EPSG:4326")
    # 2x2 cells -> 4 polygons
    assert len(grid) == 4
    assert grid.crs.to_string() == "EPSG:4326"


def test_create_vector_units_adds_id_and_crs_transform():
    poly = box(0, 0, 1, 1)
    gdf = gpd.GeoDataFrame({"geometry": [poly]}, crs="EPSG:4326")
    units = create_vector_units(gdf, unit_id_column="unit_id", crs="EPSG:4326")
    assert "unit_id" in units.columns
    assert units.crs.to_string() == "EPSG:4326"


def test_raster_from_layer_uses_bounds_and_crs():
    poly = box(0, 0, 0.02, 0.02)
    layer = gpd.GeoDataFrame({"geometry": [poly]}, crs="EPSG:4326")
    raster = raster_from_layer(layer, resolution=2000, origin="corner")
    assert raster.sizes["x"] > 0 and raster.sizes["y"] > 0
    # CRS stored either via rioxarray or attrs
    crs_attr = raster.attrs.get("crs")
    try:
        rio_crs = raster.rio.crs  # type: ignore[attr-defined]
    except Exception:
        rio_crs = None
    assert (crs_attr == "EPSG:4326") or (rio_crs is not None)


