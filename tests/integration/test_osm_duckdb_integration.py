import pytest
import geopandas as gpd
from ghsci.spatial.core.datasources.factory import DataFactory
from ghsci.spatial.core.datasources.constants import OSM, DUCKDB, GEOPANDAS, GEOARROW
import pyarrow as pa

@pytest.mark.integration
def test_osm_duckdb(duckdb_file):
    db_url = duckdb_file['duckdb_url']
    query = "SELECT * FROM test_table"

    options = {
        "type": OSM,
        "backend": {
            "type": DUCKDB,
            "db_url": db_url,  
            "query": query
        },
    }

    # Test GeoDataFrame result
    gdf = DataFactory.fetch_data(options, resultset=GEOPANDAS)
    assert isinstance(gdf, gpd.GeoDataFrame)
    assert not gdf.empty, "GeoDataFrame should not be empty"
    assert "geometry" in gdf.columns, "GeoDataFrame should have a geometry column"
    assert gdf.crs is not None, "GeoDataFrame should have a CRS"

    # Test GeoArrow result
    geoarrow_result = DataFactory.fetch_data(options, resultset=GEOARROW)
    assert isinstance(geoarrow_result, pa.Table), "GeoArrow result should be a pyarrow.Table"
    assert "geometry" in geoarrow_result.column_names, "GeoArrow Table should have a 'geometry' column"
    

    