import pytest

from ghsci.spatial.core.datasources.backend import base as backend_base
from ghsci.spatial.core.datasources.constants import (
    GEOARROW,
    GEOJSON,
    GEOPANDAS,
    OSM,
    PBF,
    RASTER,
    VECTOR,
)
from ghsci.spatial.core.datasources.factory import DataFactory
from ghsci.spatial.core.datasources.source import base as source_base

class DummyBackend:
    def __init__(self, options):
        self.options = options
    def load(self, resultset=GEOPANDAS, preprocessing_filter=None):
        return {'resultset': resultset, 'preprocessing_filter': preprocessing_filter, 'options': self.options}

class DummyDataSource:
    def __init__(self, backend, options):
        self.backend = backend
        self.options = options
    def load(self, resultset=GEOPANDAS, preprocessing_filter=None, crs=None, postprocessing_filter=None, native=True):
        return {
            'resultset': resultset,
            'preprocessing_filter': preprocessing_filter,
            'crs': crs,
            'postprocessing_filter': postprocessing_filter,
            'native': native,
            'backend': self.backend,
            'options': self.options
        }

def test_infer_types_from_path():
    assert DataFactory._infer_types_from_path('foo.pbf') == (OSM, PBF)
    assert DataFactory._infer_types_from_path('foo.geojson') == (VECTOR, GEOJSON)
    assert DataFactory._infer_types_from_path('foo.tif') == (RASTER, None)
    assert DataFactory._infer_types_from_path('foo.unknown') == (None, None)

def test_auto_detect_types(monkeypatch):
    # Patch _infer_types_from_path to control output
    monkeypatch.setattr(DataFactory, '_infer_types_from_path', staticmethod(lambda path: (VECTOR, GEOJSON)))
    # No type/backend, but path
    opts = {'path': 'foo.geojson'}
    out = DataFactory._auto_detect_types(opts)
    assert out['source']['type'] == VECTOR
    assert out['backend']['type'] == GEOJSON
    # Already has type/backend
    opts = {'source': {'type': VECTOR}, 'backend': {'type': GEOJSON}}
    out = DataFactory._auto_detect_types(opts)
    assert out['source']['type'] == VECTOR
    assert out['backend']['type'] == GEOJSON

def test_validate_config():
    # Valid config
    DataFactory._validate_config({'source': {'type': VECTOR}, 'backend': {'type': GEOJSON}})
    # Missing type
    with pytest.raises(ValueError):
        DataFactory._validate_config({'backend': {'type': GEOJSON}})
    # Missing backend
    with pytest.raises(ValueError):
        DataFactory._validate_config({'source': {'type': VECTOR}})
    # Invalid type
    with pytest.raises(ValueError):
        DataFactory._validate_config({'source': {'type': 'badtype'}, 'backend': {'type': GEOJSON}})
    # Invalid backend
    with pytest.raises(ValueError):
        DataFactory._validate_config({'source': {'type': VECTOR}, 'backend': {'type': 'badbackend'}})

def test_resolve_resultset():
    opts = {'resultset': GEOPANDAS}
    assert DataFactory._resolve_resultset(opts, None) == GEOPANDAS
    assert DataFactory._resolve_resultset(opts, GEOARROW) == GEOARROW
    with pytest.raises(ValueError):
        DataFactory._resolve_resultset(opts, 'badresultset')

def test_create_datasource(monkeypatch):
    # Patch registries
    monkeypatch.setitem(source_base.DATASOURCE_REGISTRY, VECTOR, DummyDataSource)
    monkeypatch.setitem(backend_base.BACKEND_REGISTRY, GEOJSON, DummyBackend)
    opts = {'source': {'type': VECTOR}, 'backend': {'type': GEOJSON}}
    ds = DataFactory._create_datasource(opts)
    assert isinstance(ds, DummyDataSource)
    # Unknown source
    with pytest.raises(ValueError):
        DataFactory._create_datasource({'source': {'type': 'badtype'}, 'backend': {'type': GEOJSON}})
    # Unknown backend
    with pytest.raises(ValueError):
        DataFactory._create_datasource({'source': {'type': VECTOR}, 'backend': {'type': 'badbackend'}})

def test_fetch_data(monkeypatch):
    # Patch registries and DataSource
    monkeypatch.setitem(source_base.DATASOURCE_REGISTRY, VECTOR, DummyDataSource)
    monkeypatch.setitem(backend_base.BACKEND_REGISTRY, GEOJSON, DummyBackend)
    # Minimal config dict
    opts = {'source': {'type': VECTOR}, 'backend': {'type': GEOJSON}}
    result = DataFactory.fetch_data(opts, resultset=GEOPANDAS, preprocessing_filter='x > 1', crs='EPSG:4326', postprocessing_filter='y < 2', native=False)
    assert result['resultset'] == GEOPANDAS
    assert result['preprocessing_filter'] == 'x > 1'
    assert result['crs'] == 'EPSG:4326'
    assert result['postprocessing_filter'] == 'y < 2'
    assert result['native'] is False
    # Path input
    monkeypatch.setattr(DataFactory, '_infer_types_from_path', staticmethod(lambda path: (VECTOR, GEOJSON)))
    result = DataFactory.fetch_data('foo.geojson', resultset=GEOPANDAS)
    assert result['resultset'] == GEOPANDAS
    # Kwargs override
    result = DataFactory.fetch_data(path='foo.geojson', backend=GEOJSON, source=VECTOR)
    assert result['backend'].options['path'] == 'foo.geojson'
    # Error: missing config
    with pytest.raises(ValueError):
        DataFactory.fetch_data({'backend': {'type': GEOJSON}})
    with pytest.raises(ValueError):
        DataFactory.fetch_data({'source': {'type': VECTOR}})
    # Error: unknown resultset
    with pytest.raises(ValueError):
        DataFactory.fetch_data({'source': {'type': VECTOR}, 'backend': {'type': GEOJSON}}, resultset='badresultset') 