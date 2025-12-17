"""Tests for CRS validation utilities."""

import geopandas as gpd
import networkx as nx
import numpy as np
import pytest
import xarray as xr
from pyproj import CRS
from shapely.geometry import Point, Polygon

from ghsci.spatial.utils.crs_validation import (
    DEFAULT_CRS,
    CRSInconsistencyError,
    CRSValidationError,
    get_crs_info,
    validate_and_normalize_crs,
    validate_crs_string,
)


class TestCRSValidation:
    """Test CRS validation functionality."""

    def test_validate_crs_string_valid(self):
        """Test CRS string validation with valid inputs."""
        assert validate_crs_string("EPSG:4326") is True
        assert validate_crs_string(4326) is True
        assert validate_crs_string(CRS.from_epsg(4326)) is True
        assert validate_crs_string("WGS84") is True

    def test_validate_crs_string_invalid(self):
        """Test CRS string validation with invalid inputs."""
        assert validate_crs_string("invalid_crs") is False
        assert validate_crs_string("EPSG:99999") is False
        assert validate_crs_string(None) is False

    def test_get_crs_info(self):
        """Test getting CRS information."""
        info = get_crs_info("EPSG:4326")
        assert info["valid"] is True
        assert "EPSG:4326" in info["crs_string"]
        assert info["is_geographic"] is True
        assert info["epsg_code"] == 4326

    def test_get_crs_info_invalid(self):
        """Test getting CRS information for invalid CRS."""
        info = get_crs_info("invalid_crs")
        assert info["valid"] is False
        assert "error" in info

    def test_geopandas_layers_same_crs(self):
        """Test validation with GeoPandas layers in same CRS."""
        # Create test data
        gdf1 = gpd.GeoDataFrame(
            {"id": [1, 2]}, geometry=[Point(0, 0), Point(1, 1)], crs="EPSG:4326"
        )
        gdf2 = gpd.GeoDataFrame(
            {"id": [3, 4]}, geometry=[Point(2, 2), Point(3, 3)], crs="EPSG:4326"
        )

        layers = {"layer1": gdf1, "layer2": gdf2}

        normalized_layers, final_crs = validate_and_normalize_crs(layers)

        assert final_crs == "EPSG:4326"
        assert len(normalized_layers) == 2
        assert str(normalized_layers["layer1"].crs) == "EPSG:4326"
        assert str(normalized_layers["layer2"].crs) == "EPSG:4326"

    def test_geopandas_layers_different_crs(self):
        """Test validation with GeoPandas layers in different CRS."""
        # Create test data in different CRS
        gdf1 = gpd.GeoDataFrame(
            {"id": [1, 2]}, geometry=[Point(0, 0), Point(1, 1)], crs="EPSG:4326"
        )
        gdf2 = gpd.GeoDataFrame(
            {"id": [3, 4]},
            geometry=[Point(2, 2), Point(3, 3)],
            crs="EPSG:3857",  # Web Mercator
        )

        layers = {"layer1": gdf1, "layer2": gdf2}

        # Should raise error in strict mode
        with pytest.raises(CRSInconsistencyError):
            validate_and_normalize_crs(layers, strict=True)

        # Should normalize to most common CRS in non-strict mode
        normalized_layers, final_crs = validate_and_normalize_crs(layers, strict=False)
        assert final_crs == "EPSG:4326"  # Most common
        assert str(normalized_layers["layer1"].crs) == "EPSG:4326"
        assert str(normalized_layers["layer2"].crs) == "EPSG:4326"

    def test_geopandas_layers_no_crs(self):
        """Test validation with GeoPandas layers without CRS."""
        gdf1 = gpd.GeoDataFrame(
            {"id": [1, 2]},
            geometry=[Point(0, 0), Point(1, 1)],
            # No CRS specified
        )
        gdf2 = gpd.GeoDataFrame(
            {"id": [3, 4]}, geometry=[Point(2, 2), Point(3, 3)], crs="EPSG:4326"
        )

        layers = {"layer1": gdf1, "layer2": gdf2}

        # Should work in non-strict mode
        normalized_layers, final_crs = validate_and_normalize_crs(layers, strict=False)

        assert final_crs == "EPSG:4326"
        assert str(normalized_layers["layer1"].crs) == "EPSG:4326"
        assert str(normalized_layers["layer2"].crs) == "EPSG:4326"

    def test_mixed_layer_types(self):
        """Test validation with mixed layer types."""
        # GeoPandas layer
        gdf = gpd.GeoDataFrame(
            {"id": [1, 2]}, geometry=[Point(0, 0), Point(1, 1)], crs="EPSG:4326"
        )

        # NetworkX layer
        G = nx.Graph()
        G.add_node(1, x=0, y=0)
        G.add_node(2, x=1, y=1)
        G.graph["crs"] = "EPSG:4326"

        layers = {"vector": gdf, "network": G}

        normalized_layers, final_crs = validate_and_normalize_crs(layers)

        assert final_crs == "EPSG:4326"
        assert str(normalized_layers["vector"].crs) == "EPSG:4326"
        assert normalized_layers["network"].graph["crs"] == "EPSG:4326"

    def test_xarray_layer(self):
        """Test validation with xarray DataArray layer."""
        # Create a simple xarray DataArray with CRS
        data = np.random.rand(2, 2)
        coords = {"x": [0, 1], "y": [0, 1]}
        da = xr.DataArray(data, coords=coords, dims=["y", "x"])

        # Add CRS using rioxarray if available
        try:
            import rioxarray

            da = da.rio.write_crs("EPSG:4326")
        except ImportError:
            # Skip test if rioxarray not available
            pytest.skip("rioxarray not available")

        layers = {"raster": da}

        normalized_layers, final_crs = validate_and_normalize_crs(layers)

        assert final_crs == "EPSG:4326"
        assert str(normalized_layers["raster"].rio.crs) == "EPSG:4326"

    def test_target_crs_specified(self):
        """Test validation with specific target CRS."""
        gdf1 = gpd.GeoDataFrame(
            {"id": [1, 2]}, geometry=[Point(0, 0), Point(1, 1)], crs="EPSG:4326"
        )
        gdf2 = gpd.GeoDataFrame(
            {"id": [3, 4]}, geometry=[Point(2, 2), Point(3, 3)], crs="EPSG:3857"
        )

        layers = {"layer1": gdf1, "layer2": gdf2}

        # Specify target CRS
        normalized_layers, final_crs = validate_and_normalize_crs(
            layers, target_crs="EPSG:3857", strict=False
        )

        assert final_crs == "EPSG:3857"
        assert str(normalized_layers["layer1"].crs) == "EPSG:3857"
        assert str(normalized_layers["layer2"].crs) == "EPSG:3857"

    def test_empty_layers(self):
        """Test validation with empty layers dictionary."""
        layers = {}
        normalized_layers, final_crs = validate_and_normalize_crs(layers)

        assert normalized_layers == {}
        assert final_crs == DEFAULT_CRS

    def test_invalid_crs_handling(self):
        """Test handling of invalid CRS values."""

        # Create a mock layer with invalid CRS
        class MockLayerWithInvalidCRS:
            def __init__(self):
                self.crs = "invalid_crs"

            def to_crs(self, target_crs):
                return self

        layer = MockLayerWithInvalidCRS()
        layers = {"layer1": layer}

        # Should fall back to default CRS
        normalized_layers, final_crs = validate_and_normalize_crs(layers)

        assert final_crs == DEFAULT_CRS
        # The layer should be returned unchanged but with updated CRS
        assert normalized_layers["layer1"] is layer

    def test_metadata_crs_extraction(self):
        """Test CRS extraction from metadata."""

        class MockLayer:
            def __init__(self, crs):
                self.metadata = {"crs": crs}

        layer = MockLayer("EPSG:4326")
        layers = {"layer1": layer}

        normalized_layers, final_crs = validate_and_normalize_crs(layers)

        assert final_crs == "EPSG:4326"
        assert normalized_layers["layer1"].metadata["crs"] == "EPSG:4326"

    def test_crs_normalization_aliases(self):
        """Test CRS normalization with common aliases."""
        gdf1 = gpd.GeoDataFrame({"id": [1]}, geometry=[Point(0, 0)], crs="WGS84")
        gdf2 = gpd.GeoDataFrame({"id": [2]}, geometry=[Point(1, 1)], crs="EPSG:4326")

        layers = {"layer1": gdf1, "layer2": gdf2}

        normalized_layers, final_crs = validate_and_normalize_crs(layers)

        # Both should be normalized to EPSG:4326
        assert final_crs == "EPSG:4326"
        # Note: WGS84 might remain as WGS84 in the layer, but they should be equivalent
        assert str(normalized_layers["layer1"].crs) in ["EPSG:4326", "WGS84"]
        assert str(normalized_layers["layer2"].crs) == "EPSG:4326"

    def test_error_handling(self):
        """Test error handling in CRS validation."""

        # Test with layer that causes error during transformation
        class ProblematicLayer:
            def __init__(self):
                self.crs = "EPSG:4326"

            def to_crs(self, target_crs):
                raise Exception("Transformation failed")

        layer = ProblematicLayer()
        layers = {"problematic": layer}

        # The layer should be returned unchanged if transformation fails
        # (this is the current behavior for backward compatibility)
        normalized_layers, final_crs = validate_and_normalize_crs(layers)
        assert final_crs == "EPSG:4326"
        assert normalized_layers["problematic"] is layer
