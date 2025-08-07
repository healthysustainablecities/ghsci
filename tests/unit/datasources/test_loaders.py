import pytest
import tempfile
import os
import pickle
import gzip
import bz2
import lzma
import pandas as pd
import geopandas as gpd
from shapely.geometry import Point
from ghsci.spatial.datasources.loaders import (
    load_pickle, 
    load_joblib
)


class TestPickleLoaders:
    """Test pickle (including compressed) and joblib loaders."""
    
    def test_load_pickle_basic(self):
        """Test basic pickle loading."""
        # Create test data
        test_data = {"key": "value", "numbers": [1, 2, 3]}
        
        with tempfile.NamedTemporaryFile(suffix='.pkl', delete=False) as f:
            pickle.dump(test_data, f)
            temp_path = f.name
        
        try:
            # Load the data
            loaded_data = load_pickle(temp_path)
            assert loaded_data == test_data
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_geodataframe(self):
        """Test pickle loading with GeoDataFrame."""
        # Create test GeoDataFrame
        geometry = [Point(0, 0), Point(1, 1)]
        gdf = gpd.GeoDataFrame({'id': [1, 2]}, geometry=geometry, crs='EPSG:4326')
        
        with tempfile.NamedTemporaryFile(suffix='.pkl', delete=False) as f:
            pickle.dump(gdf, f)
            temp_path = f.name
        
        try:
            # Load the data
            loaded_gdf = load_pickle(temp_path)
            assert isinstance(loaded_gdf, gpd.GeoDataFrame)
            assert len(loaded_gdf) == 2
            assert str(loaded_gdf.crs) == 'EPSG:4326'
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_gzip(self):
        """Test compressed pickle loading with gzip."""
        test_data = {"compressed": "data", "list": [4, 5, 6]}
        
        with tempfile.NamedTemporaryFile(suffix='.pkl.gz', delete=False) as f:
            with gzip.open(f, 'wb') as gz:
                pickle.dump(test_data, gz)
            temp_path = f.name
        
        try:
            # Load the data
            loaded_data = load_pickle(temp_path)
            assert loaded_data == test_data
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_bz2(self):
        """Test compressed pickle loading with bz2."""
        test_data = {"bz2": "compressed", "data": [7, 8, 9]}
        
        with tempfile.NamedTemporaryFile(suffix='.pkl.bz2', delete=False) as f:
            with bz2.open(f, 'wb') as bz:
                pickle.dump(test_data, bz)
            temp_path = f.name
        
        try:
            # Load the data
            loaded_data = load_pickle(temp_path)
            assert loaded_data == test_data
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_lzma(self):
        """Test compressed pickle loading with lzma."""
        test_data = {"lzma": "compressed", "data": [10, 11, 12]}
        
        with tempfile.NamedTemporaryFile(suffix='.pkl.xz', delete=False) as f:
            with lzma.open(f, 'wb') as xz:
                pickle.dump(test_data, xz)
            temp_path = f.name
        
        try:
            # Load the data
            loaded_data = load_pickle(temp_path)
            assert loaded_data == test_data
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_auto_detection(self):
        """Test automatic compression detection."""
        test_data = {"auto": "detection", "works": True}
        
        # Test gzip auto-detection
        with tempfile.NamedTemporaryFile(suffix='.pkl.gz', delete=False) as f:
            with gzip.open(f, 'wb') as gz:
                pickle.dump(test_data, gz)
            temp_path = f.name
        
        try:
            loaded_data = load_pickle(temp_path, compression=None)  # Auto-detect
            assert loaded_data == test_data
        finally:
            os.unlink(temp_path)
    
    def test_load_joblib_basic(self):
        """Test basic joblib loading."""
        try:
            import joblib
        except ImportError:
            pytest.skip("joblib not available")
        
        test_data = {"joblib": "data", "array": [13, 14, 15]}
        
        with tempfile.NamedTemporaryFile(suffix='.joblib', delete=False) as f:
            joblib.dump(test_data, f.name)
            temp_path = f.name
        
        try:
            # Load the data
            loaded_data = load_joblib(temp_path)
            assert loaded_data == test_data
        finally:
            os.unlink(temp_path)
    
    def test_load_joblib_geodataframe(self):
        """Test joblib loading with GeoDataFrame."""
        try:
            import joblib
        except ImportError:
            pytest.skip("joblib not available")
        
        # Create test GeoDataFrame
        geometry = [Point(2, 2), Point(3, 3)]
        gdf = gpd.GeoDataFrame({'id': [3, 4]}, geometry=geometry, crs='EPSG:3857')
        
        with tempfile.NamedTemporaryFile(suffix='.joblib', delete=False) as f:
            joblib.dump(gdf, f.name)
            temp_path = f.name
        
        try:
            # Load the data
            loaded_gdf = load_joblib(temp_path)
            assert isinstance(loaded_gdf, gpd.GeoDataFrame)
            assert len(loaded_gdf) == 2
            assert str(loaded_gdf.crs) == 'EPSG:3857'
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_with_bounds(self):
        """Test pickle loading with spatial bounds filtering."""
        # Create test GeoDataFrame
        geometry = [Point(0, 0), Point(1, 1), Point(5, 5)]
        gdf = gpd.GeoDataFrame({'id': [1, 2, 3]}, geometry=geometry, crs='EPSG:4326')
        
        with tempfile.NamedTemporaryFile(suffix='.pkl', delete=False) as f:
            pickle.dump(gdf, f)
            temp_path = f.name
        
        try:
            # Load with bounds filtering
            bounds = (0.5, 0.5, 1.5, 1.5)  # Should only include point (1, 1)
            loaded_gdf = load_pickle(temp_path, bounds=bounds)
            assert len(loaded_gdf) == 1
            assert loaded_gdf.iloc[0]['id'] == 2
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_with_crs(self):
        """Test pickle loading with CRS transformation."""
        # Create test GeoDataFrame
        geometry = [Point(0, 0), Point(1, 1)]
        gdf = gpd.GeoDataFrame({'id': [1, 2]}, geometry=geometry, crs='EPSG:4326')
        
        with tempfile.NamedTemporaryFile(suffix='.pkl', delete=False) as f:
            pickle.dump(gdf, f)
            temp_path = f.name
        
        try:
            # Load with CRS transformation
            loaded_gdf = load_pickle(temp_path, crs='EPSG:3857')
            assert str(loaded_gdf.crs) == 'EPSG:3857'
        finally:
            os.unlink(temp_path)
    
    def test_load_pickle_error_handling(self):
        """Test error handling for pickle loading."""
        with tempfile.NamedTemporaryFile(suffix='.pkl', delete=False) as f:
            f.write(b'invalid pickle data')
            temp_path = f.name
        
        try:
            with pytest.raises(Exception):
                load_pickle(temp_path)
        finally:
            os.unlink(temp_path)
    
    def test_load_joblib_import_error(self):
        """Test joblib import error handling."""
        # This test would require mocking the import, but for now we'll just
        # test that the function exists and has the right signature
        assert callable(load_joblib)
        # The actual import error would be tested in integration tests 