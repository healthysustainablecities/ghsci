import os
import geopandas as gpd
import pyarrow as pa
from ghsci.spatial.core.datasources.factory import DataFactory
from ghsci.spatial.core.datasources.constants import GEOPANDAS, GEOARROW

test_geojson_path = os.path.join(os.path.dirname(__file__), '../../files/test_nofilter_noclip_compact_sorted.parquet')

def test_fetch_data_minimal(monkeypatch):
    # Patch __init__ to avoid file IO
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.__init__',
        lambda self, options: setattr(self, 'options', options)
    )
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.load',
        lambda self, resultset=GEOPANDAS, preprocessing_filter=None, crs=None, postprocessing_filter=None, native=True: gpd.GeoDataFrame({'geometry': []}, geometry='geometry', crs='EPSG:4326')
    )
    gdf = DataFactory.fetch_data('dummy.geojson')
    assert isinstance(gdf, gpd.GeoDataFrame)
    assert gdf.crs is not None

def test_fetch_data_path_kwarg(monkeypatch):
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.__init__',
        lambda self, options: setattr(self, 'options', options)
    )
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.load',
        lambda self, resultset=GEOPANDAS, preprocessing_filter=None, crs=None, postprocessing_filter=None, native=True: gpd.GeoDataFrame({'geometry': []}, geometry='geometry', crs='EPSG:4326')
    )
    gdf = DataFactory.fetch_data(path='dummy.geojson')
    assert isinstance(gdf, gpd.GeoDataFrame)

def test_fetch_data_with_resultset(monkeypatch):
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.__init__',
        lambda self, options: setattr(self, 'options', options)
    )
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.load',
        lambda self, resultset=GEOARROW, preprocessing_filter=None, crs=None, postprocessing_filter=None, native=True: pa.table({'geometry': []})
    )
    tbl = DataFactory.fetch_data('dummy.geojson', resultset=GEOARROW)
    assert isinstance(tbl, pa.Table)

def test_fetch_data_with_backend_override(monkeypatch):
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.__init__',
        lambda self, options: setattr(self, 'options', options)
    )
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.load',
        lambda self, resultset=GEOPANDAS, preprocessing_filter=None, crs=None, postprocessing_filter=None, native=True: gpd.GeoDataFrame({'geometry': []}, geometry='geometry', crs='EPSG:4326')
    )
    gdf = DataFactory.fetch_data('dummy.geojson', backend='geojson')
    assert isinstance(gdf, gpd.GeoDataFrame)

def test_fetch_data_advanced(monkeypatch):
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.__init__',
        lambda self, options: setattr(self, 'options', options)
    )
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.load',
        lambda self, resultset=GEOPANDAS, preprocessing_filter=None, crs=None, postprocessing_filter=None, native=True: gpd.GeoDataFrame({'geometry': []}, geometry='geometry', crs='EPSG:4326')
    )
    options = {
        'source': {'type': 'vector'},
        'backend': {'type': 'geojson', 'path': 'dummy.geojson'},
        'resultset': 'geopandas'
    }
    gdf = DataFactory.fetch_data(options)
    assert isinstance(gdf, gpd.GeoDataFrame)

def test_fetch_data_kwargs_to_backend(monkeypatch):
    # Test that extra kwargs go into backend config
    def fake_init(self, options):
        assert options['path'] == 'dummy.geojson'
        assert options['foo'] == 'bar'
        self.options = options
    monkeypatch.setattr('ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.__init__', fake_init)
    monkeypatch.setattr(
        'ghsci.spatial.core.datasources.backend.geojson_backend.GeoJSONBackend.load',
        lambda self, resultset=GEOPANDAS, preprocessing_filter=None, crs=None, postprocessing_filter=None, native=True: gpd.GeoDataFrame({'geometry': []}, geometry='geometry', crs='EPSG:4326')
    )
    gdf = DataFactory.fetch_data('dummy.geojson', foo='bar')
    assert isinstance(gdf, gpd.GeoDataFrame) 