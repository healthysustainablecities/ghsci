"""Unit tests for population.py flexible geometry and CRS handling."""

import pytest
import json
import tempfile
import os
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path

# Import the functions under test
from ghsci.spatial.utils.population import (
    load_ghs_pop,
    _extract_geometry_and_crs,
    _is_wgs84,
    _get_wgs84_bounds,
    _clip_to_geometry,
    _generate_cache_key,
    _extract_from_geojson_dict,
    _extract_from_geojson_string
)


class TestGeometryExtraction:
    """Test geometry and CRS extraction from different input types."""
    
    def test_tuple_bounds_with_crs(self):
        """Test extracting geometry from tuple bounds with CRS."""
        bounds = (12.4, 41.8, 12.5, 41.9)
        crs = "EPSG:4326"
        
        geom, extracted_crs = _extract_geometry_and_crs(bounds, crs)
        
        assert hasattr(geom, 'bounds')
        assert geom.bounds == bounds
        assert extracted_crs == "EPSG:4326"
    
    def test_tuple_bounds_without_crs_raises_error(self):
        """Test that tuple bounds without CRS raises ValueError."""
        bounds = (12.4, 41.8, 12.5, 41.9)
        
        with pytest.raises(ValueError, match="CRS parameter is required when using tuple bounds"):
            _extract_geometry_and_crs(bounds, None)
    
    def test_invalid_tuple_bounds_raises_error(self):
        """Test that invalid tuple bounds raise ValueError."""
        # Test wrong number of elements - this will trigger unpacking error first
        with pytest.raises(ValueError, match="not enough values to unpack"):
            _extract_geometry_and_crs((12.4, 41.8, 12.5), "EPSG:4326")
        
        # Test invalid bounds (minx >= maxx)
        with pytest.raises(ValueError, match="Invalid bounds format"):
            _extract_geometry_and_crs((12.5, 41.8, 12.4, 41.9), "EPSG:4326")
        
        # Test invalid bounds (miny >= maxy)
        with pytest.raises(ValueError, match="Invalid bounds format"):
            _extract_geometry_and_crs((12.4, 41.9, 12.5, 41.8), "EPSG:4326")
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_geodataframe_with_crs(self, mock_gpd):
        """Test extracting geometry from GeoDataFrame with CRS."""
        # Mock GeoDataFrame
        mock_gdf = Mock()
        mock_gdf.crs = Mock()
        mock_gdf.crs.to_string.return_value = "EPSG:3857"
        mock_gdf.__len__ = Mock(return_value=1)
        mock_gdf.geometry.iloc = [Mock()]
        
        # Test single geometry
        geom, crs = _extract_geometry_and_crs(mock_gdf, None)
        
        assert geom == mock_gdf.geometry.iloc[0]
        assert crs == "EPSG:3857"
        mock_gdf.crs.to_string.assert_called_once()
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_geodataframe_multi_geometry_union(self, mock_gpd):
        """Test extracting geometry from multi-geometry GeoDataFrame."""
        # Mock GeoDataFrame with multiple geometries
        mock_gdf = Mock()
        mock_gdf.crs = Mock()
        mock_gdf.crs.to_string.return_value = "EPSG:4326"
        mock_gdf.__len__ = Mock(return_value=3)
        mock_union_result = Mock()
        mock_gdf.union_all.return_value = mock_union_result
        
        geom, crs = _extract_geometry_and_crs(mock_gdf, None)
        
        assert geom == mock_union_result
        assert crs == "EPSG:4326"
        mock_gdf.union_all.assert_called_once()
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_geodataframe_without_crs_raises_error(self, mock_gpd):
        """Test that GeoDataFrame without CRS raises ValueError."""
        mock_gdf = Mock()
        mock_gdf.crs = None
        
        with pytest.raises(ValueError, match="GeoDataFrame must have a CRS defined"):
            _extract_geometry_and_crs(mock_gdf, None)
    
    @patch('ghsci.spatial.utils.population.shapely', None)
    def test_geodataframe_without_geopandas_raises_error(self):
        """Test that GeoDataFrame input without geopandas raises ImportError."""
        mock_gdf = Mock()
        
        with patch('ghsci.spatial.utils.population.gpd', None):
            with pytest.raises(ImportError, match="geopandas is required for GeoDataFrame input"):
                _extract_geometry_and_crs(mock_gdf, None)
    
    def test_shapely_geometry_with_crs(self):
        """Test extracting Shapely geometry with CRS."""
        # Mock shapely geometry - ensure it doesn't have 'crs' and 'geometry' attributes
        mock_geom = Mock()
        mock_geom.__geo_interface__ = {"type": "Polygon"}
        # Remove 'crs' and 'geometry' attributes so it's not detected as GeoDataFrame
        del mock_geom.crs
        del mock_geom.geometry
        crs = "EPSG:3857"
        
        geom, extracted_crs = _extract_geometry_and_crs(mock_geom, crs)
        
        assert geom == mock_geom
        assert extracted_crs == "EPSG:3857"
    
    def test_shapely_geometry_without_crs_raises_error(self):
        """Test that Shapely geometry without CRS raises ValueError."""
        mock_geom = Mock()
        mock_geom.__geo_interface__ = {"type": "Polygon"}
        # Remove 'crs' and 'geometry' attributes so it's not detected as GeoDataFrame
        del mock_geom.crs
        del mock_geom.geometry
        
        with pytest.raises(ValueError, match="CRS parameter is required for Shapely geometries"):
            _extract_geometry_and_crs(mock_geom, None)
    
    @patch('ghsci.spatial.utils.population.shapely', None)
    def test_shapely_geometry_without_shapely_raises_error(self):
        """Test that Shapely geometry input without shapely raises ImportError."""
        mock_geom = Mock()
        mock_geom.__geo_interface__ = {"type": "Polygon"}
        # Remove 'crs' and 'geometry' attributes so it's not detected as GeoDataFrame
        del mock_geom.crs
        del mock_geom.geometry
        
        with pytest.raises(ImportError, match="shapely is required for shapely geometry input"):
            _extract_geometry_and_crs(mock_geom, "EPSG:4326")
    
    def test_unsupported_geometry_type_raises_error(self):
        """Test that unsupported geometry types raise ValueError."""
        unsupported_geom = [1, 2, 3, 4]  # List is not supported
        
        with pytest.raises(ValueError, match="Unsupported geometry type"):
            _extract_geometry_and_crs(unsupported_geom, "EPSG:4326")


class TestGeoJSONHandling:
    """Test GeoJSON dict and string handling."""
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_geojson_dict_with_crs(self, mock_gpd):
        """Test extracting geometry from GeoJSON dict with CRS."""
        geojson_dict = {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]},
            "crs": {"type": "name", "properties": {"name": "EPSG:4326"}}
        }
        
        # Mock geopandas
        mock_gdf = Mock()
        mock_gdf.crs = None  # Initially no CRS detected
        mock_gdf.set_crs.return_value = mock_gdf
        mock_gdf.geometry.iloc = [Mock()]
        mock_gpd.GeoDataFrame.from_features.return_value = mock_gdf
        
        # Mock crs after setting
        mock_crs = Mock()
        mock_crs.to_string.return_value = "EPSG:4326"
        mock_gdf.crs = mock_crs
        
        geom, crs = _extract_from_geojson_dict(geojson_dict)
        
        assert geom == mock_gdf.geometry.iloc[0]
        assert crs == "EPSG:4326"
        mock_gpd.GeoDataFrame.from_features.assert_called_once_with([geojson_dict])
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_geojson_dict_without_crs_raises_error(self, mock_gpd):
        """Test that GeoJSON dict without CRS raises ValueError."""
        geojson_dict = {
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
        }
        
        # Mock geopandas
        mock_gdf = Mock()
        mock_gdf.crs = None
        mock_gpd.GeoDataFrame.from_features.return_value = mock_gdf
        
        with pytest.raises(ValueError, match="GeoJSON must include CRS information"):
            _extract_from_geojson_dict(geojson_dict)
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_geojson_file_path(self, mock_gpd):
        """Test extracting geometry from GeoJSON file path."""
        file_path = "test.geojson"
        
        # Mock geopandas read_file
        mock_gdf = Mock()
        mock_crs = Mock()
        mock_crs.to_string.return_value = "EPSG:4326"
        mock_gdf.crs = mock_crs
        mock_union_result = Mock()
        mock_gdf.union_all.return_value = mock_union_result
        mock_gpd.read_file.return_value = mock_gdf
        
        geom, crs = _extract_from_geojson_string(file_path)
        
        assert geom == mock_union_result
        assert crs == "EPSG:4326"
        mock_gpd.read_file.assert_called_once_with(file_path)
    
    @patch('ghsci.spatial.utils.population.json')
    def test_geojson_string_parsing(self, mock_json):
        """Test parsing GeoJSON from string."""
        geojson_string = '{"type": "Feature", "geometry": {...}}'
        geojson_dict = {"type": "Feature", "geometry": {"type": "Polygon"}}
        
        mock_json.loads.return_value = geojson_dict
        
        # Mock the _extract_from_geojson_dict function
        with patch('ghsci.spatial.utils.population._extract_from_geojson_dict') as mock_extract:
            mock_extract.return_value = (Mock(), "EPSG:4326")
            
            geom, crs = _extract_from_geojson_string(geojson_string)
            
            mock_json.loads.assert_called_once_with(geojson_string)
            mock_extract.assert_called_once_with(geojson_dict)
    
    def test_invalid_geojson_string_raises_error(self):
        """Test that invalid GeoJSON string raises ValueError."""
        invalid_string = "invalid json"
        
        # Mock json.loads to raise JSONDecodeError
        with patch('ghsci.spatial.utils.population.json') as mock_json_module:
            mock_json_module.loads.side_effect = json.JSONDecodeError("msg", "doc", 0)
            mock_json_module.JSONDecodeError = json.JSONDecodeError
            
            with pytest.raises(ValueError, match="Invalid GeoJSON string"):
                _extract_from_geojson_string(invalid_string)


class TestCRSHandling:
    """Test CRS validation and transformation logic."""
    
    @patch('ghsci.spatial.utils.population.CRS')
    def test_is_wgs84_with_pyproj(self, mock_crs_class):
        """Test WGS84 detection using pyproj."""
        # Mock CRS objects
        mock_input_crs = Mock()
        mock_wgs84_crs = Mock()
        mock_input_crs.equals.return_value = True
        
        mock_crs_class.from_user_input.return_value = mock_input_crs
        mock_crs_class.from_epsg.return_value = mock_wgs84_crs
        
        result = _is_wgs84("EPSG:4326")
        
        assert result is True
        mock_crs_class.from_user_input.assert_called_once_with("EPSG:4326")
        mock_crs_class.from_epsg.assert_called_once_with(4326)
        mock_input_crs.equals.assert_called_once_with(mock_wgs84_crs)
    
    @patch('ghsci.spatial.utils.population.CRS', None)
    def test_is_wgs84_fallback_string_comparison(self):
        """Test WGS84 detection fallback to string comparison."""
        assert _is_wgs84("EPSG:4326") is True
        assert _is_wgs84("WGS84") is True
        assert _is_wgs84("WGS 84") is True
        assert _is_wgs84("epsg:4326") is True
        assert _is_wgs84("EPSG:3857") is False
        assert _is_wgs84("UTM 33N") is False
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_get_wgs84_bounds_no_transform_needed(self, mock_gpd):
        """Test getting WGS84 bounds when already in WGS84."""
        mock_geom = Mock()
        mock_geom.bounds = (12.4, 41.8, 12.5, 41.9)
        
        with patch('ghsci.spatial.utils.population._is_wgs84', return_value=True):
            bounds = _get_wgs84_bounds(mock_geom, "EPSG:4326")
        
        assert bounds == (12.4, 41.8, 12.5, 41.9)
        # Should not call geopandas transformation
        mock_gpd.GeoDataFrame.assert_not_called()
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_get_wgs84_bounds_with_transform(self, mock_gpd):
        """Test getting WGS84 bounds with CRS transformation."""
        mock_geom = Mock()
        mock_geom.bounds = (1382000, 5147000, 1383000, 5148000)  # Web Mercator
        
        # Mock transformation
        mock_gdf = Mock()
        mock_gdf_wgs84 = Mock()
        mock_transformed_geom = Mock()
        mock_transformed_geom.bounds = (12.4, 41.8, 12.5, 41.9)
        mock_gdf_wgs84.geometry.iloc = [mock_transformed_geom]
        mock_gdf.to_crs.return_value = mock_gdf_wgs84
        mock_gpd.GeoDataFrame.return_value = mock_gdf
        
        with patch('ghsci.spatial.utils.population._is_wgs84', return_value=False):
            bounds = _get_wgs84_bounds(mock_geom, "EPSG:3857")
        
        assert bounds == (12.4, 41.8, 12.5, 41.9)
        mock_gpd.GeoDataFrame.assert_called_once_with([1], geometry=[mock_geom], crs="EPSG:3857")
        mock_gdf.to_crs.assert_called_once_with("EPSG:4326")


class TestClippingLogic:
    """Test raster clipping functionality."""
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_clip_to_geometry_no_transform(self, mock_gpd):
        """Test clipping when geometry is already in WGS84."""
        mock_data_array = Mock()
        mock_geom = Mock()
        mock_geom.bounds = (12.4, 41.8, 12.5, 41.9)
        
        mock_clipped = Mock()
        mock_data_array.sel.return_value = mock_clipped
        
        with patch('ghsci.spatial.utils.population._is_wgs84', return_value=True):
            result = _clip_to_geometry(mock_data_array, mock_geom, "EPSG:4326")
        
        assert result == mock_clipped
        mock_data_array.sel.assert_called_once_with(x=slice(12.4, 12.5), y=slice(41.9, 41.8))
        # Should not call geopandas transformation
        mock_gpd.GeoDataFrame.assert_not_called()
    
    @patch('ghsci.spatial.utils.population.gpd')
    def test_clip_to_geometry_with_transform(self, mock_gpd):
        """Test clipping with CRS transformation."""
        mock_data_array = Mock()
        mock_geom = Mock()
        
        # Mock transformation
        mock_gdf = Mock()
        mock_gdf_wgs84 = Mock()
        mock_transformed_geom = Mock()
        mock_transformed_geom.bounds = (12.4, 41.8, 12.5, 41.9)
        mock_gdf_wgs84.geometry.iloc = [mock_transformed_geom]
        mock_gdf.to_crs.return_value = mock_gdf_wgs84
        mock_gpd.GeoDataFrame.return_value = mock_gdf
        
        mock_clipped = Mock()
        mock_data_array.sel.return_value = mock_clipped
        
        with patch('ghsci.spatial.utils.population._is_wgs84', return_value=False):
            result = _clip_to_geometry(mock_data_array, mock_geom, "EPSG:3857")
        
        assert result == mock_clipped
        mock_gpd.GeoDataFrame.assert_called_once_with([1], geometry=[mock_geom], crs="EPSG:3857")
        mock_gdf.to_crs.assert_called_once_with("EPSG:4326")
        mock_data_array.sel.assert_called_once_with(x=slice(12.4, 12.5), y=slice(41.9, 41.8))


class TestCacheKeyGeneration:
    """Test cache key generation for different geometry types."""
    
    def test_cache_key_tuple_bounds(self):
        """Test cache key generation for tuple bounds."""
        bounds = (12.4, 41.8, 12.5, 41.9)
        
        with patch('ghsci.spatial.utils.population.cache_key') as mock_cache_key:
            mock_cache_key.return_value = "test_key"
            
            key = _generate_cache_key(bounds, "EPSG:4326", 2025, "3ss")
            
            mock_cache_key.assert_called_once_with(
                geometry="bounds_(12.4, 41.8, 12.5, 41.9)",
                crs="EPSG:4326",
                year=2025,
                resolution="3ss"
            )
            assert key == "test_key"
    
    def test_cache_key_shapely_geometry(self):
        """Test cache key generation for Shapely geometry."""
        mock_geom = Mock()
        # Make sure wkt returns a string, not a Mock
        mock_geom.wkt = "POLYGON ((12.4 41.8, 12.5 41.8, 12.5 41.9, 12.4 41.9, 12.4 41.8))"
        # Remove 'geometry' attribute so it's not detected as GeoDataFrame
        del mock_geom.geometry
        
        with patch('ghsci.spatial.utils.population.cache_key') as mock_cache_key:
            mock_cache_key.return_value = "test_key"
            
            key = _generate_cache_key(mock_geom, "EPSG:4326", 2025, "3ss")
            
            # Should generate MD5 hash of WKT
            args = mock_cache_key.call_args[1]
            assert args['crs'] == "EPSG:4326"
            assert args['year'] == 2025
            assert args['resolution'] == "3ss"
            assert args['geometry'].startswith("geom_")
            assert len(args['geometry']) == 21  # "geom_" + 16 char hash
    
    def test_cache_key_geodataframe(self):
        """Test cache key generation for GeoDataFrame."""
        mock_gdf = Mock()
        mock_union_geom = Mock()
        mock_union_geom.wkt = "POLYGON ((12.4 41.8, 12.5 41.8, 12.5 41.9, 12.4 41.9, 12.4 41.8))"
        mock_gdf.union_all.return_value = mock_union_geom
        
        with patch('ghsci.spatial.utils.population.cache_key') as mock_cache_key:
            mock_cache_key.return_value = "test_key"
            
            key = _generate_cache_key(mock_gdf, "EPSG:3857", 2020, "30ss")
            
            # Should use union_all() and generate hash
            mock_gdf.union_all.assert_called_once()
            args = mock_cache_key.call_args[1]
            assert args['crs'] == "EPSG:3857"
            assert args['year'] == 2020
            assert args['resolution'] == "30ss"
            assert args['geometry'].startswith("geom_")


class TestIntegrationWithMocking:
    """Integration tests with mocked external dependencies."""
    
    @patch('ghsci.spatial.utils.population.cache')
    @patch('ghsci.spatial.utils.population._load_population_data')
    def test_load_ghs_pop_with_cache(self, mock_load_data, mock_cache):
        """Test load_ghs_pop with caching enabled."""
        bounds = (12.4, 41.8, 12.5, 41.9)
        mock_data = Mock()
        mock_cache.get.return_value = mock_data
        
        result = load_ghs_pop(geometry=bounds, crs="EPSG:4326", use_cache=True)
        
        assert result == mock_data
        mock_cache.get.assert_called_once()
        # Should not call _load_population_data directly since cache hit
        mock_load_data.assert_not_called()
    
    @patch('ghsci.spatial.utils.population.cache')
    @patch('ghsci.spatial.utils.population._load_population_data')
    def test_load_ghs_pop_without_cache(self, mock_load_data, mock_cache):
        """Test load_ghs_pop with caching disabled."""
        bounds = (12.4, 41.8, 12.5, 41.9)
        mock_data = Mock()
        mock_load_data.return_value = mock_data
        
        result = load_ghs_pop(geometry=bounds, crs="EPSG:4326", use_cache=False)
        
        assert result == mock_data
        mock_load_data.assert_called_once_with(bounds, "EPSG:4326", 2025, "3ss")
        # Should not use cache
        mock_cache.get.assert_not_called()


class TestErrorHandlingEdgeCases:
    """Test error handling and edge cases."""
    
    @patch('ghsci.spatial.utils.population.box', None)
    def test_tuple_bounds_without_shapely_raises_error(self):
        """Test that tuple bounds without shapely raises ImportError."""
        bounds = (12.4, 41.8, 12.5, 41.9)
        
        with pytest.raises(ImportError, match="shapely is required for geometry handling"):
            _extract_geometry_and_crs(bounds, "EPSG:4326")
    
    @patch('ghsci.spatial.utils.population.gpd', None)
    def test_get_wgs84_bounds_without_geopandas_raises_error(self):
        """Test that CRS transformation without geopandas raises ImportError."""
        mock_geom = Mock()
        
        with patch('ghsci.spatial.utils.population._is_wgs84', return_value=False):
            with pytest.raises(ImportError, match="geopandas is required for CRS transformation"):
                _get_wgs84_bounds(mock_geom, "EPSG:3857")
    
    def test_geojson_string_without_json_raises_error(self):
        """Test that GeoJSON string parsing without json module raises ImportError."""
        geojson_string = '{"type": "Feature"}'
        
        # Patch json to be None in the function
        with patch('ghsci.spatial.utils.population.json', None):
            with pytest.raises(ImportError, match="json module is required for GeoJSON string parsing"):
                _extract_from_geojson_string(geojson_string)