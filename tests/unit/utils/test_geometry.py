"""Unit tests for geometry.py place name functionality."""

import pytest
from unittest.mock import Mock, patch, MagicMock
from pathlib import Path

# Import the functions under test
from ghsci.spatial.utils.geometry import (
    normalize_geometry_input,
    no_boundary_params_provided,
    normalize_geometry_from_kwargs,
    normalize_boundary_from_kwargs,
    _handle_place_name,
    _handle_region,
    _handle_bounds,
    _handle_geometry,
    _handle_file_path,
    _handle_geodataframe,
    _normalize_crs
)


class TestPlaceNameHandling:
    """Test place name input handling."""
    
    def test_handle_place_name_success(self):
        """Test successful place name geocoding."""
        # Mock OSMnx geocoding
        mock_gdf = Mock()
        mock_geom = Mock()
        mock_geom.bounds = (7.5, 45.0, 7.8, 45.2)
        mock_gdf.geometry.iloc = [mock_geom]
        mock_gdf.crs = "EPSG:4326"
        mock_gdf.empty = False
        
        with patch('builtins.__import__') as mock_import:
            # Mock the osmnx import
            mock_osmnx = Mock()
            mock_osmnx.geocoder.geocode_to_gdf.return_value = mock_gdf
            mock_import.return_value = mock_osmnx
            
            geom, crs = _handle_place_name("Turin, Italy")
            
            assert geom == mock_geom
            assert crs == "EPSG:4326"
            mock_osmnx.geocoder.geocode_to_gdf.assert_called_once_with("Turin, Italy")
    
    def test_handle_place_name_empty_result(self):
        """Test place name geocoding with empty result."""
        # Mock empty GeoDataFrame
        mock_gdf = Mock()
        mock_gdf.empty = True
        
        with patch('builtins.__import__') as mock_import:
            # Mock the osmnx import
            mock_osmnx = Mock()
            mock_osmnx.geocoder.geocode_to_gdf.return_value = mock_gdf
            mock_import.return_value = mock_osmnx
            
            with pytest.raises(ValueError, match="No geometry found for place: Turin, Italy"):
                _handle_place_name("Turin, Italy")
    
    def test_handle_place_name_empty_input(self):
        """Test place name with empty input."""
        with pytest.raises(ValueError, match="Place name cannot be empty"):
            _handle_place_name("")
        
        with pytest.raises(ValueError, match="Place name cannot be empty"):
            _handle_place_name("   ")
    
    def test_handle_place_name_no_osmnx(self):
        """Test place name geocoding without OSMnx."""
        with patch('builtins.__import__') as mock_import:
            mock_import.side_effect = ImportError("No module named 'osmnx'")
            
            with pytest.raises(ImportError, match="OSMnx is required for place name geocoding"):
                _handle_place_name("Turin, Italy")
    
    def test_handle_place_name_geocoding_error(self):
        """Test place name geocoding with error."""
        with patch('builtins.__import__') as mock_import:
            # Mock the osmnx import
            mock_osmnx = Mock()
            mock_osmnx.geocoder.geocode_to_gdf.side_effect = Exception("Geocoding failed")
            mock_import.return_value = mock_osmnx
            
            with pytest.raises(ValueError, match="Failed to geocode place 'Turin, Italy': Geocoding failed"):
                _handle_place_name("Turin, Italy")


class TestNormalizeGeometryInput:
    """Test the main normalize_geometry_input function."""
    
    def test_normalize_geometry_input_place(self):
        """Test normalize_geometry_input with place parameter."""
        with patch('ghsci.spatial.utils.geometry._handle_place_name') as mock_handle:
            mock_handle.return_value = (Mock(), "EPSG:4326")
            
            geom, crs = normalize_geometry_input(place="Turin, Italy")
            
            mock_handle.assert_called_once_with("Turin, Italy")
    
    def test_normalize_geometry_input_no_inputs(self):
        """Test normalize_geometry_input with no inputs."""
        with pytest.raises(ValueError, match="Must provide exactly one of: region, geometry, bounds, or place"):
            normalize_geometry_input()
    
    def test_normalize_geometry_input_multiple_inputs(self):
        """Test normalize_geometry_input with multiple inputs."""
        with pytest.raises(ValueError, match="Must provide exactly one of: region, geometry, bounds, or place"):
            normalize_geometry_input(place="Turin, Italy", bounds=(0, 0, 1, 1))
    
    def test_normalize_geometry_input_place_priority(self):
        """Test that place takes priority over other inputs."""
        with patch('ghsci.spatial.utils.geometry._handle_place_name') as mock_handle:
            mock_handle.return_value = (Mock(), "EPSG:4326")
            
            # Should call _handle_place_name even if other inputs are provided
            # Note: The current implementation doesn't allow multiple inputs,
            # so this test verifies the validation works correctly
            with pytest.raises(ValueError, match="Must provide exactly one of: region, geometry, bounds, or place"):
                normalize_geometry_input(
                    place="Turin, Italy",
                    bounds=(0, 0, 1, 1),
                    crs="EPSG:4326"
                )
    
    def test_normalize_geometry_input_region_fallback(self):
        """Test normalize_geometry_input with region when place is None."""
        mock_region = Mock()
        mock_region.geometry = Mock()
        mock_region.crs = "EPSG:4326"
        
        with patch('ghsci.spatial.utils.geometry._handle_region') as mock_handle:
            mock_handle.return_value = (Mock(), "EPSG:4326")
            
            geom, crs = normalize_geometry_input(region=mock_region)
            
            mock_handle.assert_called_once_with(mock_region)
    
    def test_normalize_geometry_input_bounds_fallback(self):
        """Test normalize_geometry_input with bounds when place is None."""
        bounds = (0, 0, 1, 1)
        crs = "EPSG:4326"
        
        with patch('ghsci.spatial.utils.geometry._handle_bounds') as mock_handle:
            mock_handle.return_value = (Mock(), "EPSG:4326")
            
            geom, crs = normalize_geometry_input(bounds=bounds, crs=crs)
            
            mock_handle.assert_called_once_with(bounds, crs)
    
    def test_normalize_geometry_input_geometry_fallback(self):
        """Test normalize_geometry_input with geometry when place is None."""
        mock_geom = Mock()
        
        with patch('ghsci.spatial.utils.geometry._handle_geometry') as mock_handle:
            mock_handle.return_value = (Mock(), "EPSG:4326")
            
            geom, crs = normalize_geometry_input(geometry=mock_geom, crs="EPSG:4326")
            
            mock_handle.assert_called_once_with(mock_geom, "EPSG:4326")


class TestNoBoundaryParamsProvided:
    def test_no_params_true_on_all_missing(self):
        assert no_boundary_params_provided() is True

    def test_no_params_false_when_any_present(self):
        assert no_boundary_params_provided(place="X") is False
        assert no_boundary_params_provided(bounds=(0, 0, 1, 1)) is False
        assert no_boundary_params_provided(crs="EPSG:4326") is False
        class _R:
            geometry = object()
            crs = "EPSG:4326"
        assert no_boundary_params_provided(region=_R()) is False
        from shapely.geometry import Point
        assert no_boundary_params_provided(geometry=Point(0, 0)) is False

    def test_no_params_treats_blank_and_empty_as_missing(self):
        assert no_boundary_params_provided(place="  ") is True
        assert no_boundary_params_provided(crs="   ") is True
        assert no_boundary_params_provided(bounds=()) is True
        # Unknown kwargs are ignored
        assert no_boundary_params_provided(foo="bar") is True


class TestNormalizeFromKwargsHelpers:
    def test_normalize_geometry_from_kwargs_raises_on_missing(self):
        with pytest.raises(ValueError, match="Must provide one of: geometry, place, region, or bounds"):
            normalize_geometry_from_kwargs()

    def test_normalize_boundary_from_kwargs_raises_on_missing(self):
        with pytest.raises(ValueError, match="Must provide one of: geometry, place, region, or bounds"):
            normalize_boundary_from_kwargs()


class TestIntegration:
    """Integration tests for place name functionality."""
    
    def test_place_name_integration(self):
        """Test full integration of place name handling."""
        # Mock OSMnx geocoding
        mock_gdf = Mock()
        mock_geom = Mock()
        mock_geom.bounds = (7.5, 45.0, 7.8, 45.2)
        mock_gdf.geometry.iloc = [mock_geom]
        mock_gdf.crs = "EPSG:4326"
        mock_gdf.empty = False
        
        with patch('builtins.__import__') as mock_import:
            # Mock the osmnx import
            mock_osmnx = Mock()
            mock_osmnx.geocoder.geocode_to_gdf.return_value = mock_gdf
            mock_import.return_value = mock_osmnx
            
            # Test through the main function
            geom, crs = normalize_geometry_input(place="Turin, Italy")
            
            assert geom == mock_geom
            assert crs == "EPSG:4326"
            mock_osmnx.geocoder.geocode_to_gdf.assert_called_once_with("Turin, Italy")
