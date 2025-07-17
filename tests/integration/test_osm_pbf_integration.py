from unittest import result
import pytest
import geopandas as gpd
from ghsci.spatial.core.datasources.factory import DataFactory
from ghsci.settings import config
from ghsci.spatial.core.datasources.constants import GEOPANDAS, OSM, PBF

@pytest.mark.integration
def test_osm_extract_from_pbf_to_geodataframe():
    # Path to the PBF file from config
    pbf_path = config.osm_extract_path

    # Configuration for OSMSource with PBFBackend
    options = {
        "type": OSM,
        "backend": {
            "type": PBF,
            "path": pbf_path,
        },
        "resultset": GEOPANDAS
    }

    # Use the high-level fetch_data API
    gdf = DataFactory.fetch_data(options)

    # Assertions
    assert isinstance(gdf, gpd.GeoDataFrame)
    assert not gdf.empty, "GeoDataFrame should not be empty"
    assert "geometry" in gdf.columns, "GeoDataFrame should have a geometry column"
    assert gdf.crs is not None, "GeoDataFrame should have a CRS"

   
