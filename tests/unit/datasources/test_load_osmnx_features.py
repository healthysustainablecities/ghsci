import types
from typing import Any, Dict, Tuple

import geopandas as gpd
import pytest
from shapely.geometry import Point

import ghsci.spatial.datasources.loaders as loaders

# -----------------------------------------------------------------------------
# Helpers & fixtures
# -----------------------------------------------------------------------------


def _make_dummy_gdf(
    lat: float = 44.05, lon: float = 7.05, epsg: int = 4326
) -> gpd.GeoDataFrame:
    """Return a 1-row GeoDataFrame whose point falls into the default bbox."""
    return gpd.GeoDataFrame({"id": [1]}, geometry=[Point(lon, lat)], crs=f"EPSG:{epsg}")


@pytest.fixture(autouse=True)
def patch_osmnx(monkeypatch):
    """Monkey-patch the `_get_osmnx` function to return a fake osmnx module.

    The fake implementation accepts *both* the legacy signature (4 positional
    coords) and the modern one (bbox tuple as first positional or keyword).
    """

    def fake_features_from_bbox(*args, tags: Dict[str, Any] | None = None, **kwargs):
        # Accept either (north, south, east, west) or ((n,s,e,w),)
        if len(args) == 1 and isinstance(args[0], (tuple, list)) and len(args[0]) == 4:
            north, south, east, west = args[0]
        elif len(args) == 4:
            north, south, east, west = args
        else:
            raise TypeError("Unsupported signature in fake_features_from_bbox")
        _ = north, south, east, west  # just to silence linters
        return _make_dummy_gdf()

    def fake_features_from_place(
        place: str, *, tags: Dict[str, Any] | None = None, **kwargs
    ):
        gdf = _make_dummy_gdf()
        gdf["place"] = place
        return gdf

    # Create fake settings object
    fake_settings = types.SimpleNamespace(
        use_cache=True,
        log_console=False,
        cache_folder="./cache",
        data_folder="./cache",
        downloads_folder="./cache",
        imgs_folder="./cache",
        logs_folder="./cache",
    )

    fake_ox = types.SimpleNamespace(
        features_from_bbox=fake_features_from_bbox,
        features_from_place=fake_features_from_place,
        settings=fake_settings,
    )

    # Patch the _get_osmnx function to return our fake module
    def fake_get_osmnx():
        return fake_ox

    monkeypatch.setattr(loaders, "_get_osmnx", fake_get_osmnx, raising=True)
    yield


# -----------------------------------------------------------------------------
# Test cases
# -----------------------------------------------------------------------------


def test_load_with_bounds_only():
    bbox: Tuple[float, float, float, float] = (7.0, 44.0, 7.1, 44.1)
    gdf = loaders.load_osmnx_features(
        bounds=bbox, crs="EPSG:4326", tags={"amenity": "school"}
    )
    assert isinstance(gdf, gpd.GeoDataFrame)
    assert len(gdf) == 1


def test_load_with_place_only():
    place = "Turin, Italy"
    gdf = loaders.load_osmnx_features(place=place, tags={"amenity": "school"})
    assert isinstance(gdf, gpd.GeoDataFrame)
    assert gdf["place"].iloc[0] == place


def test_error_when_neither_place_nor_bounds():
    with pytest.raises(
        ValueError
    ):  # Changed from TypeError to ValueError based on our implementation
        loaders.load_osmnx_features(tags={"amenity": "school"})


def test_tags_passed_via_kwargs():
    bbox = (7.0, 44.0, 7.1, 44.1)
    gdf = loaders.load_osmnx_features(
        bounds=bbox, crs="EPSG:4326", **{"tags": {"amenity": "school"}}
    )
    assert len(gdf) == 1


def test_crs_transformation():
    bbox = (7.0, 44.0, 7.1, 44.1)
    target_crs = "EPSG:3857"
    gdf = loaders.load_osmnx_features(
        bounds=bbox, crs=target_crs, tags={"amenity": "school"}
    )
    assert gdf.crs.to_epsg() == 3857
