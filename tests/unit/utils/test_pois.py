"""
Unit tests for POI (Points of Interest) module.

Simple and straight-to-the-point tests covering all major functionality.
"""

from unittest.mock import MagicMock, Mock, patch

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point

from ghsci.spatial.utils.pois import (
    _build_duckdb_query,
    _filter_by_tags,
    _resolve_tags,
    _validate_bbox,
    _validate_tag_dictionary,
    extract_pois_from_duckdb,
    extract_pois_from_geodataframe,
    extract_pois_from_overpass,
    extract_pois_from_pbf,
    load_tags_from_csv,
)


class TestTagResolution:
    """Test tag resolution functionality."""

    def test_resolve_tags_direct_dict(self):
        """Test direct dictionary input."""
        tags = {"amenity": "restaurant"}
        result = _resolve_tags(tags=tags)
        assert result == tags

    @patch("ghsci.spatial.utils.pois.load_config")
    def test_resolve_tags_none_input(self, mock_config):
        """Test None input raises error."""
        mock_config.return_value.osm.pois_file = None
        with pytest.raises(ValueError, match="No tags provided"):
            _resolve_tags()

    def test_resolve_tags_invalid_type(self):
        """Test invalid input type raises error."""
        with pytest.raises(AttributeError):  # _validate_tag_dictionary will raise this
            _resolve_tags(tags=123)

    @patch("ghsci.spatial.utils.pois.load_config")
    def test_resolve_tags_config_default(self, mock_config):
        """Test config default loading."""
        mock_config.return_value.osm.pois_file = "test.csv"
        with patch("ghsci.spatial.utils.pois.load_tags_from_csv") as mock_load:
            mock_load.return_value = {"amenity": "restaurant"}
            result = _resolve_tags()
            assert result == {"amenity": "restaurant"}


class TestTagValidation:
    """Test tag validation functionality."""

    def test_validate_tag_dictionary_valid(self):
        """Test valid tag dictionary."""
        tags = {"amenity": "restaurant", "cuisine": "italian"}
        _validate_tag_dictionary(tags)  # Should not raise

    def test_validate_tag_dictionary_empty_key(self):
        """Test empty key raises error."""
        tags = {"": "value"}
        with pytest.raises(ValueError, match="Invalid tag key"):
            _validate_tag_dictionary(tags)

    def test_validate_tag_dictionary_invalid_value(self):
        """Test invalid value type raises error."""
        tags = {"amenity": object()}
        with pytest.raises(ValueError, match="Invalid tag value"):
            _validate_tag_dictionary(tags)


class TestCSVLoading:
    """Test CSV tag loading functionality."""

    def test_load_tags_from_csv_valid(self, tmp_path):
        """Test loading valid CSV file."""
        csv_file = tmp_path / "tags.csv"
        csv_file.write_text("key,value\namenity,restaurant\ncuisine,italian")

        result = load_tags_from_csv(str(csv_file))
        assert result == {"amenity": "restaurant", "cuisine": "italian"}

    def test_load_tags_from_csv_missing_file(self):
        """Test missing file raises error."""
        with pytest.raises(FileNotFoundError):
            load_tags_from_csv("nonexistent.csv")

    def test_load_tags_from_csv_invalid_format(self, tmp_path):
        """Test invalid CSV format raises error."""
        csv_file = tmp_path / "invalid.csv"
        csv_file.write_text("invalid,format,here")

        with pytest.raises(ValueError, match="must have 'key' and 'value' columns"):
            load_tags_from_csv(str(csv_file))

    def test_load_tags_from_csv_list_values(self, tmp_path):
        """Test CSV with list values."""
        csv_file = tmp_path / "tags.csv"
        csv_file.write_text('key,value\namenity,"[restaurant,cafe]"')

        result = load_tags_from_csv(str(csv_file))
        assert result == {"amenity": ["restaurant", "cafe"]}

    def test_load_tags_from_csv_boolean_values(self, tmp_path):
        """Test CSV with boolean values."""
        csv_file = tmp_path / "tags.csv"
        csv_file.write_text("key,value\nhighway,True")

        result = load_tags_from_csv(str(csv_file))
        assert result == {"highway": True}


class TestBBoxValidation:
    """Test bounding box validation."""

    def test_validate_bbox_valid(self):
        """Test valid bounding box."""
        bbox = (7.5, 44.9, 7.6, 45.0)
        _validate_bbox(bbox)  # Should not raise

    def test_validate_bbox_wrong_length(self):
        """Test wrong length raises error."""
        with pytest.raises(ValueError, match="exactly 4 coordinates"):
            _validate_bbox((7.5, 44.9, 7.6))

    def test_validate_bbox_invalid_coordinates(self):
        """Test invalid coordinates raises error."""
        with pytest.raises(ValueError, match="must be numbers"):
            _validate_bbox(("a", 44.9, 7.6, 45.0))

    def test_validate_bbox_invalid_order(self):
        """Test invalid coordinate order raises error."""
        with pytest.raises(ValueError, match="Left coordinate must be less"):
            _validate_bbox((7.6, 44.9, 7.5, 45.0))


class TestQueryBuilding:
    """Test SQL query building."""

    def test_build_duckdb_query_single_value(self):
        """Test query with single value."""
        query = _build_duckdb_query(
            "test_table", {"amenity": "restaurant"}, "test_schema"
        )
        expected = 'SELECT * FROM "test_schema"."test_table" WHERE "amenity" = ?'
        assert query == expected

    def test_build_duckdb_query_list_values(self):
        """Test query with list values."""
        query = _build_duckdb_query(
            "test_table", {"amenity": ["restaurant", "cafe"]}, "test_schema"
        )
        expected = 'SELECT * FROM "test_schema"."test_table" WHERE "amenity" IN (?, ?)'
        assert query == expected

    def test_build_duckdb_query_boolean_true(self):
        """Test query with boolean true."""
        query = _build_duckdb_query("test_table", {"highway": True}, "test_schema")
        expected = 'SELECT * FROM "test_schema"."test_table" WHERE "highway" IS NOT NULL AND "highway" != \'\''
        assert query == expected

    def test_build_duckdb_query_boolean_false(self):
        """Test query with boolean false."""
        query = _build_duckdb_query("test_table", {"highway": False}, "test_schema")
        expected = 'SELECT * FROM "test_schema"."test_table" WHERE "highway" IS NULL OR "highway" = \'\''
        assert query == expected

    def test_build_duckdb_query_multiple_tags(self):
        """Test query with multiple tags."""
        query = _build_duckdb_query(
            "test_table", {"amenity": "restaurant", "cuisine": "italian"}, "test_schema"
        )
        expected = 'SELECT * FROM "test_schema"."test_table" WHERE "amenity" = ? OR "cuisine" = ?'
        assert query == expected

    def test_build_duckdb_query_no_schema(self):
        """Test query without schema."""
        query = _build_duckdb_query("test_table", {"amenity": "restaurant"})
        expected = 'SELECT * FROM "public"."test_table" WHERE "amenity" = ?'
        assert query == expected


class TestGeoDataFrameFiltering:
    """Test GeoDataFrame filtering functionality."""

    @pytest.fixture
    def sample_gdf(self):
        """Create sample GeoDataFrame for testing."""
        return gpd.GeoDataFrame(
            {
                "amenity": ["restaurant", "cafe", "school", "restaurant"],
                "name": ["Restaurant A", "Cafe B", "School C", "Restaurant D"],
                "geometry": [
                    Point(7.5, 45.0),
                    Point(7.6, 45.0),
                    Point(7.7, 45.0),
                    Point(7.8, 45.0),
                ],
            },
            crs="EPSG:4326",
        )

    def test_filter_by_tags_single_value(self, sample_gdf):
        """Test filtering with single value."""
        result = _filter_by_tags(sample_gdf, {"amenity": "restaurant"})
        assert len(result) == 2
        assert all(result["amenity"] == "restaurant")

    def test_filter_by_tags_list_values(self, sample_gdf):
        """Test filtering with list values."""
        result = _filter_by_tags(sample_gdf, {"amenity": ["restaurant", "cafe"]})
        assert len(result) == 3
        assert all(result["amenity"].isin(["restaurant", "cafe"]))

    def test_filter_by_tags_boolean_true(self, sample_gdf):
        """Test filtering with boolean true."""
        result = _filter_by_tags(sample_gdf, {"amenity": True})
        assert len(result) == 4  # All have amenity values

    def test_filter_by_tags_boolean_false(self, sample_gdf):
        """Test filtering with boolean false."""
        result = _filter_by_tags(sample_gdf, {"amenity": False})
        assert len(result) == 0  # All have amenity values

    def test_filter_by_tags_multiple_tags(self, sample_gdf):
        """Test filtering with multiple tags (OR logic)."""
        result = _filter_by_tags(
            sample_gdf, {"amenity": "restaurant", "name": "Restaurant A"}
        )
        # OR logic: returns records with amenity=restaurant OR name=Restaurant A
        # This includes both Restaurant A and Restaurant D (both have amenity=restaurant)
        assert len(result) == 2
        # Check that we have both restaurants
        assert "Restaurant A" in result["name"].values
        assert "Restaurant D" in result["name"].values

    def test_filter_by_tags_no_matches(self, sample_gdf):
        """Test filtering with no matches."""
        result = _filter_by_tags(sample_gdf, {"amenity": "hospital"})
        assert len(result) == 0

    def test_filter_by_tags_empty_gdf(self):
        """Test filtering empty GeoDataFrame."""
        empty_gdf = gpd.GeoDataFrame(columns=["amenity", "geometry"])
        result = _filter_by_tags(empty_gdf, {"amenity": "restaurant"})
        assert len(result) == 0

    def test_filter_by_tags_empty_tags(self, sample_gdf):
        """Test filtering with empty tags."""
        result = _filter_by_tags(sample_gdf, {})
        assert len(result) == len(sample_gdf)  # No filtering applied


class TestExtractPOIsFromGeoDataFrame:
    """Test extract_pois_from_geodataframe function."""

    @pytest.fixture
    def sample_gdf(self):
        """Create sample GeoDataFrame for testing."""
        return gpd.GeoDataFrame(
            {
                "amenity": ["restaurant", "cafe", "school"],
                "geometry": [Point(7.5, 45.0), Point(7.6, 45.0), Point(7.7, 45.0)],
            },
            crs="EPSG:4326",
        )

    def test_extract_pois_from_geodataframe_direct_dict(self, sample_gdf):
        """Test extraction with direct dictionary."""
        result = extract_pois_from_geodataframe(
            sample_gdf, tags={"amenity": "restaurant"}
        )
        assert len(result) == 1
        assert result.iloc[0]["amenity"] == "restaurant"

    def test_extract_pois_from_geodataframe_list_values(self, sample_gdf):
        """Test extraction with list values."""
        result = extract_pois_from_geodataframe(
            sample_gdf, tags={"amenity": ["restaurant", "cafe"]}
        )
        assert len(result) == 2
        assert all(result["amenity"].isin(["restaurant", "cafe"]))

    def test_extract_pois_from_geodataframe_as_points_false(self, sample_gdf):
        """Test extraction with as_points=False."""
        result = extract_pois_from_geodataframe(
            sample_gdf, tags={"amenity": "restaurant"}, as_points=False
        )
        assert len(result) == 1
        assert result.iloc[0]["amenity"] == "restaurant"

    def test_extract_pois_from_geodataframe_empty_gdf(self):
        """Test extraction with empty GeoDataFrame."""
        empty_gdf = gpd.GeoDataFrame(columns=["geometry"], crs="EPSG:4326")
        result = extract_pois_from_geodataframe(
            empty_gdf, tags={"amenity": "restaurant"}
        )
        assert len(result) == 0

    def test_extract_pois_from_geodataframe_invalid_input(self):
        """Test extraction with invalid input."""
        with pytest.raises(ValueError, match="Expected GeoDataFrame"):
            extract_pois_from_geodataframe("not a gdf", tags={"amenity": "restaurant"})


class TestExtractPOIsFromDuckDB:
    """Test extract_pois_from_duckdb function."""

    @patch("ghsci.spatial.utils.pois.create_backend")
    def test_extract_pois_from_duckdb_basic(self, mock_create_backend):
        """Test basic DuckDB extraction."""
        # Mock backend
        mock_backend = Mock()
        mock_backend.query.return_value = pd.DataFrame(
            {"amenity": ["restaurant"], "geometry": [Point(7.5, 45.0)]}
        )
        mock_create_backend.return_value = mock_backend

        result = extract_pois_from_duckdb(tags={"amenity": "restaurant"})

        assert len(result) == 1
        mock_create_backend.assert_called_once()
        mock_backend.query.assert_called_once()

    @patch("ghsci.spatial.utils.pois.create_backend")
    def test_extract_pois_from_duckdb_with_schema(self, mock_create_backend):
        """Test DuckDB extraction with schema."""
        mock_backend = Mock()
        mock_backend.query.return_value = pd.DataFrame({"amenity": ["restaurant"]})
        mock_create_backend.return_value = mock_backend

        extract_pois_from_duckdb(schema="test_schema", tags={"amenity": "restaurant"})

        # Check that schema was passed to backend
        call_args = mock_create_backend.call_args[1]
        assert call_args["schema"] == "test_schema"

    @patch("ghsci.spatial.utils.pois.create_backend")
    def test_extract_pois_from_duckdb_with_db_url(self, mock_create_backend):
        """Test DuckDB extraction with db_url."""
        mock_backend = Mock()
        mock_backend.query.return_value = pd.DataFrame({"amenity": ["restaurant"]})
        mock_create_backend.return_value = mock_backend

        extract_pois_from_duckdb(db_url="test.db", tags={"amenity": "restaurant"})

        # Check that db_url was passed to backend
        call_args = mock_create_backend.call_args[1]
        assert call_args["db_url"] == "test.db"

    @patch("ghsci.spatial.utils.pois.create_backend")
    def test_extract_pois_from_duckdb_no_results(self, mock_create_backend):
        """Test DuckDB extraction with no results."""
        mock_backend = Mock()
        mock_backend.query.return_value = pd.DataFrame()  # Empty result
        mock_create_backend.return_value = mock_backend

        result = extract_pois_from_duckdb(tags={"amenity": "restaurant"})

        assert len(result) == 0
        assert isinstance(result, gpd.GeoDataFrame)


class TestExtractPOIsFromOverpass:
    """Test extract_pois_from_overpass function."""

    @patch("ghsci.spatial.utils.pois.load_osmnx_features")
    def test_extract_pois_from_overpass_place(self, mock_load_features):
        """Test Overpass extraction with place name."""
        mock_load_features.return_value = gpd.GeoDataFrame(
            {"amenity": ["restaurant"], "geometry": [Point(7.5, 45.0)]}, crs="EPSG:4326"
        )

        result = extract_pois_from_overpass(
            "Turin, Italy", tags={"amenity": "restaurant"}
        )

        assert len(result) == 1
        mock_load_features.assert_called_once()

    @patch("ghsci.spatial.utils.pois.load_osmnx_features")
    def test_extract_pois_from_overpass_bbox(self, mock_load_features):
        """Test Overpass extraction with bounding box."""
        mock_load_features.return_value = gpd.GeoDataFrame(
            {"amenity": ["restaurant"], "geometry": [Point(7.5, 45.0)]}, crs="EPSG:4326"
        )

        bbox = (7.5, 44.9, 7.6, 45.0)
        result = extract_pois_from_overpass(bbox, tags={"amenity": "restaurant"})

        assert len(result) == 1
        mock_load_features.assert_called_once()

    def test_extract_pois_from_overpass_invalid_bbox(self):
        """Test Overpass extraction with invalid bbox."""
        with pytest.raises(ValueError, match="Left coordinate must be less"):
            extract_pois_from_overpass(
                (7.6, 44.9, 7.5, 45.0), tags={"amenity": "restaurant"}
            )

    def test_extract_pois_from_overpass_empty_place(self):
        """Test Overpass extraction with empty place name."""
        with pytest.raises(ValueError, match="Place name cannot be empty"):
            extract_pois_from_overpass("", tags={"amenity": "restaurant"})


class TestExtractPOIsFromPBF:
    """Test extract_pois_from_pbf function."""

    @patch("ghsci.spatial.utils.pois.load")
    @patch("ghsci.spatial.utils.pois.create_backend")
    def test_extract_pois_from_pbf_basic(self, mock_create_backend, mock_load):
        """Test PBF extraction."""
        # Mock load function
        mock_load.return_value = gpd.GeoDataFrame(
            {"amenity": ["restaurant"], "geometry": [Point(7.5, 45.0)]}, crs="EPSG:4326"
        )

        # Mock backend
        mock_backend = Mock()
        mock_backend.filter_by_tags.return_value = gpd.GeoDataFrame(
            {"amenity": ["restaurant"], "geometry": [Point(7.5, 45.0)]}, crs="EPSG:4326"
        )
        mock_create_backend.return_value = mock_backend

        with patch("os.path.exists", return_value=True):
            result = extract_pois_from_pbf("test.pbf", tags={"amenity": "restaurant"})

        assert len(result) == 1
        mock_load.assert_called_once()

    def test_extract_pois_from_pbf_wrong_extension(self):
        """Test PBF extraction with wrong file extension."""
        with pytest.raises(ValueError, match="Expected PBF file"):
            extract_pois_from_pbf("test.txt", tags={"amenity": "restaurant"})

    def test_extract_pois_from_pbf_file_not_found(self):
        """Test PBF extraction with missing file."""
        with pytest.raises(FileNotFoundError, match="PBF file not found"):
            extract_pois_from_pbf("nonexistent.pbf", tags={"amenity": "restaurant"})


class TestIntegration:
    """Integration tests for POI module."""

    def test_full_workflow_geodataframe(self):
        """Test full workflow with GeoDataFrame."""
        # Create test data
        gdf = gpd.GeoDataFrame(
            {
                "amenity": ["restaurant", "cafe", "school"],
                "name": ["Restaurant A", "Cafe B", "School C"],
                "geometry": [Point(7.5, 45.0), Point(7.6, 45.0), Point(7.7, 45.0)],
            },
            crs="EPSG:4326",
        )

        # Test extraction
        result = extract_pois_from_geodataframe(gdf, tags={"amenity": "restaurant"})

        # Verify result
        assert len(result) == 1
        assert result.iloc[0]["amenity"] == "restaurant"
        assert result.iloc[0]["name"] == "Restaurant A"

    def test_tag_resolution_workflow(self):
        """Test complete tag resolution workflow."""
        # Test direct dict
        tags = _resolve_tags(tags={"amenity": "restaurant"})
        assert tags == {"amenity": "restaurant"}

        # Test validation
        _validate_tag_dictionary(tags)

        # Test query building
        query = _build_duckdb_query("test_table", tags, "test_schema")
        assert "amenity" in query
        assert "?" in query  # Parameterized query uses placeholders

    def test_error_handling_workflow(self):
        """Test error handling workflow."""
        # Test invalid bbox
        with pytest.raises(ValueError):
            _validate_bbox((7.6, 44.9, 7.5, 45.0))

        # Test invalid tags
        with pytest.raises(ValueError):
            _validate_tag_dictionary({"": "value"})

        # Test invalid input type
        with pytest.raises(AttributeError):  # _validate_tag_dictionary will raise this
            _resolve_tags(tags=123)
