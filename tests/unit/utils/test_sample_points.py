"""
Unit tests for sample_points module.

Test the efficient sample points generation functionality.
"""

import pytest
import numpy as np
import pandas as pd
import geopandas as gpd
from shapely.geometry import LineString, Point

from ghsci.spatial.utils.sample_points import (
    generate_sample_points,
    DEFAULT_SAMPLING_INTERVAL,
    MAX_POINTS_PER_EDGE
)


class TestSamplePoints:
    """Test sample points generation functionality."""
    
    @pytest.fixture
    def sample_edges(self):
        """Create sample network edges for testing."""
        edges_data = {
            'geometry': [
                LineString([(0, 0), (100, 0)]),      # 100m horizontal
                LineString([(0, 0), (0, 50)]),       # 50m vertical
                LineString([(0, 0), (75, 75)])       # ~106m diagonal
            ]
        }
        return gpd.GeoDataFrame(edges_data, crs='EPSG:32632')
    
    @pytest.fixture
    def sample_edges_multiindex(self):
        """Create sample edges with MultiIndex (OSMnx-style)."""
        edges_data = {
            'geometry': [
                LineString([(0, 0), (100, 0)]),
                LineString([(0, 0), (0, 50)])
            ]
        }
        edges = gpd.GeoDataFrame(edges_data, crs='EPSG:32632')
        edges.index = pd.MultiIndex.from_tuples([(1, 2), (2, 3)], names=['u', 'v'])
        return edges
    
    def test_generate_sample_points_basic(self, sample_edges):
        """Test basic sample points generation."""
        points = generate_sample_points(sample_edges, sampling_interval=25)
        
        assert len(points) > 0
        assert isinstance(points, gpd.GeoDataFrame)
        assert points.crs == sample_edges.crs
        
        # Check required columns
        required_columns = [
            'point_id', 'edge_id', 'metres', 'n1', 'n2',
            'n1_distance', 'n2_distance', 'min_distance_to_endpoint', 'geometry'
        ]
        for col in required_columns:
            assert col in points.columns
    
    def test_generate_sample_points_sampling_interval(self, sample_edges):
        """Test different sampling intervals."""
        # 25m interval
        points_25 = generate_sample_points(sample_edges, sampling_interval=25)
        
        # 50m interval
        points_50 = generate_sample_points(sample_edges, sampling_interval=50)
        
        # 50m should have fewer points than 25m
        assert len(points_50) < len(points_25)
        
        # Check distance ranges
        assert points_25['metres'].max() <= 106.1  # Diagonal line length
        assert points_50['metres'].max() <= 106.1
    
    def test_generate_sample_points_multiindex(self, sample_edges_multiindex):
        """Test with MultiIndex edges (OSMnx-style)."""
        points = generate_sample_points(sample_edges_multiindex, sampling_interval=25)
        
        assert len(points) > 0
        
        # Check that n1, n2 are populated from MultiIndex
        assert points['n1'].notna().any()
        assert points['n2'].notna().any()
        
        # Check node IDs match MultiIndex
        unique_n1 = points['n1'].dropna().unique()
        unique_n2 = points['n2'].dropna().unique()
        
        assert 1 in unique_n1 or 2 in unique_n1
        assert 2 in unique_n2 or 3 in unique_n2
    
    def test_generate_sample_points_distance_calculations(self, sample_edges):
        """Test distance calculations are correct."""
        points = generate_sample_points(sample_edges, sampling_interval=25)
        
        # Check distance calculations
        for _, point in points.iterrows():
            # n1_distance + n2_distance should equal edge length
            total_distance = point['n1_distance'] + point['n2_distance']
            
            # Get the edge length
            edge_id = point['edge_id']
            edge_length = sample_edges.iloc[edge_id].geometry.length
            
            # Allow small floating point differences
            assert abs(total_distance - edge_length) < 1e-10
            
            # min_distance_to_endpoint should be minimum of n1_distance and n2_distance
            expected_min = min(point['n1_distance'], point['n2_distance'])
            assert abs(point['min_distance_to_endpoint'] - expected_min) < 1e-10
    
    def test_generate_sample_points_empty_input(self):
        """Test handling of empty input."""
        empty_edges = gpd.GeoDataFrame({'geometry': []}, crs='EPSG:32632')
        
        with pytest.raises(ValueError, match="edges cannot be None or empty"):
            generate_sample_points(empty_edges)
    
    def test_generate_sample_points_invalid_interval(self, sample_edges):
        """Test handling of invalid sampling interval."""
        with pytest.raises(ValueError, match="sampling_interval must be positive"):
            generate_sample_points(sample_edges, sampling_interval=0)
        
        with pytest.raises(ValueError, match="sampling_interval must be positive"):
            generate_sample_points(sample_edges, sampling_interval=-10)
    
    def test_generate_sample_points_max_points_limit(self, sample_edges):
        """Test maximum points per edge limit."""
        # Use very small max_points_per_edge
        points = generate_sample_points(sample_edges, sampling_interval=10, max_points_per_edge=2)
        
        # Check that no edge has more than 2 points
        points_per_edge = points.groupby('edge_id').size()
        assert all(count <= 2 for count in points_per_edge)
    
    def test_generate_sample_points_geographic_crs(self):
        """Test with geographic CRS (should project to UTM and return to original)."""
        edges_data = {
            'geometry': [
                LineString([(7.5, 45.0), (7.6, 45.0)]),  # Turin area
                LineString([(7.5, 45.0), (7.5, 45.1)])
            ]
        }
        edges = gpd.GeoDataFrame(edges_data, crs='EPSG:4326')
        
        points = generate_sample_points(edges, sampling_interval=1000)  # 1km interval
        
        assert len(points) > 0
        assert points.crs == edges.crs  # Should be transformed back to original CRS
        
        # Verify that coordinates are in the original CRS (geographic)
        for _, point in points.iterrows():
            # Geographic coordinates should be in degrees
            assert -180 <= point.geometry.x <= 180
            assert -90 <= point.geometry.y <= 90
    
    def test_generate_sample_points_no_crs_raises_error(self):
        """Test that no CRS raises an exception."""
        edges_data = {
            'geometry': [
                LineString([(0, 0), (100, 0)]),
                LineString([(0, 0), (0, 50)])
            ]
        }
        edges = gpd.GeoDataFrame(edges_data, crs=None)
        
        with pytest.raises(ValueError, match="Edges must have a CRS specified"):
            generate_sample_points(edges, sampling_interval=25)
    
    def test_generate_sample_points_constants(self):
        """Test module constants."""
        assert DEFAULT_SAMPLING_INTERVAL == 100
        assert MAX_POINTS_PER_EDGE == 1000
    
    def test_generate_sample_points_point_distribution(self, sample_edges):
        """Test that points are distributed correctly along edges."""
        points = generate_sample_points(sample_edges, sampling_interval=25)
        
        # Check that we have points at the start (0m) and end of each edge
        edge_groups = points.groupby('edge_id')
        
        for edge_id, edge_points in edge_groups:
            # Should have at least start and end points
            assert len(edge_points) >= 2
            
            # Should have point at 0m (start)
            assert 0.0 in edge_points['metres'].values
            
            # Should have point at or near the end
            edge_length = sample_edges.iloc[edge_id].geometry.length
            max_distance = edge_points['metres'].max()
            assert abs(max_distance - edge_length) < 25  # Within sampling interval
    
    def test_generate_sample_points_geometry_types(self, sample_edges):
        """Test handling of different geometry types."""
        # Add a Point geometry (invalid for edges) while preserving CRS
        invalid_edges = sample_edges.copy()
        new_row = gpd.GeoDataFrame({'geometry': [Point(0, 0)]}, crs=sample_edges.crs)
        invalid_edges = gpd.GeoDataFrame(pd.concat([invalid_edges, new_row], ignore_index=True), crs=sample_edges.crs)
        
        points = generate_sample_points(invalid_edges, sampling_interval=25)
        
        # Should still work, filtering out invalid geometries
        assert len(points) > 0
        
        # Check that we only have Point geometries in the result (sample points are Points)
        for _, point in points.iterrows():
            assert point.geometry.geom_type == 'Point' 