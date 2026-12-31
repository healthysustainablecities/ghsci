"""Tier 2 — the reusable ``ghsci.roi`` module.

Covers the geometry helpers (``coerce_to_polygonal``, ``read_polygon_from_file``,
``geometry_from_wkt`` / ``geometry_from_geojson``), the ``require_osm_pin_pair``
validator, and ``resolve_roi`` over every source (bounds / file / place / wkt /
geojson). ``place`` uses an injected fake geocoder — no network.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
import shapely
from hypothesis import given
from hypothesis import strategies as st
from shapely.geometry import (
    GeometryCollection,
    LineString,
    MultiPolygon,
    Point,
    Polygon,
    box,
    mapping,
)

from ghsci.roi import (
    BoundsSpec,
    FileSpec,
    GeoJSONSpec,
    PlaceSpec,
    ROIError,
    WKTSpec,
    require_osm_pin_pair,
    require_valid_lonlat_bbox,
    resolve_roi,
)
from ghsci.roi._geometry import (
    MetricCrsError,
    NoGeometryError,
    SourceCrsBoundsError,
    _auto_utm_crs,
    buffer_polygon,
    check_metric_crs,
    coerce_to_polygonal,
    densify_region,
    distance_error,
    geometry_from_geojson,
    geometry_from_wkt,
    measurement_domain,
    read_polygon_from_file_with_provenance,
    read_vector_features,
    region_metric_crs,
    resolve_metric_crs,
    validate_lonlat_bounds,
    validate_metric_crs,
)
from ghsci.roi._where import (
    WHERE_MAX_DEPTH,
    WHERE_MESSAGES,
    WhereError,
    respell_gdal_where,
    validate_where_expression,
    where_excerpt,
)
from ghsci.spatial.geo import reproject
from ghsci.testing import FakeGeocodingService, make_geocode_result


def read_polygon_from_file(
    path: str, layer: str | None, where: str | None, *, source_crs: str = "EPSG:4326"
) -> Any:
    """Geometry-only convenience for these tests (the public helper returns a
    ``FilePolygonResult``; tests here only assert on the geometry)."""
    return read_polygon_from_file_with_provenance(
        path, layer, where, source_crs=source_crs
    ).geometry


def _write_gpkg(
    path: Path, polygons: list[Any], attrs: list[dict] | None = None
) -> None:
    rows = attrs or [{} for _ in polygons]
    gpd.GeoDataFrame(rows, geometry=polygons, crs="EPSG:4326").to_file(
        path, driver="GPKG"
    )


# ---- the metric CRS is accepted by its measured distance error ----

_LONDON = box(-0.27, 51.42, 0.03, 51.58)


def _box(lon: float, lat: float, half: float = 0.15) -> Polygon:
    return box(lon - half, lat - half / 2, lon + half, lat + half / 2)


# Figures measured on these boxes on 2026-12-30.
@pytest.mark.unit
@pytest.mark.parametrize(
    ("crs", "lon", "lat", "error"),
    [
        ("EPSG:25832", 12.57, 55.68, 0.00027),  # Copenhagen
        ("EPSG:27700", -0.12, 51.50, 0.00022),
        ("EPSG:2065", 14.42, 50.08, 0.0001),  # Ferro prime meridian
        ("EPSG:3978", -79.38, 43.65, 0.0246),  # Toronto
        ("EPSG:5070", -80.19, 25.76, 0.0101),  # Miami
        ("EPSG:3035", -9.14, 38.72, 0.0136),  # Lisbon: 0.3 % axes, 1.4 % diagonals
        ("EPSG:32628", 7.68, 45.07, 0.0396),  # Turin in a far zone
        ("EPSG:3857", 0.0, 0.0, 0.0067),  # equator: factors say 0, distances 0.7 %
    ],
)
def test_distance_error(crs: str, lon: float, lat: float, error: float) -> None:
    assert distance_error(crs, _box(lon, lat)) == pytest.approx(error, rel=0.05)


@pytest.mark.unit
def test_a_crs_with_its_own_prime_meridian_is_accepted() -> None:
    # Bourges; the system counts longitude from Paris. Measured on 2026-12-31.
    error = check_metric_crs("EPSG:27572", _box(2.40, 47.08))
    assert error == pytest.approx(0.000116, rel=0.05)


@pytest.mark.unit
def test_a_point_the_projection_cannot_reach_is_an_infinite_error() -> None:
    assert distance_error("EPSG:32633", _box(105, 0)) == math.inf


@pytest.mark.unit
def test_a_crs_the_earth_cannot_be_transformed_to_is_an_infinite_error() -> None:
    # The Moon's: its point factors are finite, the transformer cannot be built.
    assert distance_error("ESRI:103878", _LONDON) == math.inf


@pytest.mark.unit
def test_a_seam_is_an_enormous_error() -> None:
    assert distance_error("EPSG:3832", box(-30.1, -0.1, -29.9, 0.1)) > 100


@pytest.mark.unit
@pytest.mark.parametrize(
    ("crs", "lon", "lat"),
    [
        ("EPSG:25832", 12.57, 55.68),
        ("EPSG:25833", 10.75, 59.91),
        ("EPSG:2193", 174.78, -41.29),
    ],
)
def test_check_accepts_accurate_crs(crs: str, lon: float, lat: float) -> None:
    assert check_metric_crs(crs, _box(lon, lat)) <= 0.005


@pytest.mark.unit
@pytest.mark.parametrize(
    ("crs", "lon", "lat"),
    [
        ("EPSG:3978", -79.38, 43.65),
        ("EPSG:3035", -9.14, 38.72),
        ("EPSG:3857", 0.0, 0.0),
        ("EPSG:8857", -0.12, 51.50),  # equal area is not equal distance
    ],
)
def test_check_refuses_by_measurement(crs: str, lon: float, lat: float) -> None:
    with pytest.raises(MetricCrsError) as err:
        check_metric_crs(crs, _box(lon, lat))
    # diagnostics.py routes on the "metric_crs " prefix.
    assert str(err.value).startswith(f"metric_crs {crs} ")
    assert "does not measure this region true to scale" in str(err.value)
    assert "(limit 0.5%)" in str(err.value)
    assert err.value.error_code == "metric_crs_invalid"
    assert err.value.suggested_crs.startswith("EPSG:32")
    assert (
        f"Use the local UTM zone {err.value.suggested_crs}, or remove metric_crs"
    ) in str(err.value)


@pytest.mark.unit
def test_a_region_too_wide_for_one_zone_is_not_sent_back_to_it() -> None:
    with pytest.raises(MetricCrsError) as err:
        region_metric_crs(
            box(0.0, 0.0, 16.0, 1.0), None, buffer_m=0.0, accept_distortion=False
        )
    message = str(err.value)
    assert message.startswith("metric_crs EPSG:32632 ")  # diagnostics.py's prefix
    assert "too wide for a single UTM zone" in message
    assert "set metric_crs to a projection made for the area" in message
    assert "Use the local UTM zone" not in message
    assert "remove metric_crs" not in message
    assert err.value.error_code == "metric_crs_invalid"
    assert err.value.suggested_crs is None


@pytest.mark.unit
def test_a_refused_automatic_zone_never_says_to_remove_a_setting_that_is_unset() -> (
    None
):
    # most of its area in zone 31, the middle of its box in zone 32
    region = box(3.2, 0.0, 4.2, 1.0).union(box(4.2, 0.0, 9.4, 0.05))
    with pytest.raises(MetricCrsError) as err:
        region_metric_crs(region, None, buffer_m=0.0, accept_distortion=False)
    message = str(err.value)
    assert message.startswith("metric_crs EPSG:32631 ")
    assert "Set metric_crs to the local UTM zone EPSG:32632." in message
    assert "remove" not in message


@pytest.mark.unit
@pytest.mark.parametrize("crs", ["EPSG:3857", "EPSG:2263"], ids=["distorted", "feet"])
def test_a_refusal_names_the_setting_that_holds_the_crs(crs: str) -> None:
    with pytest.raises(ValueError, match=r"^aggregation\.grid_crs ") as err:
        check_metric_crs(crs, _LONDON, setting="aggregation.grid_crs")
    assert "metric_crs" not in str(err.value)
    # the code that sends the reader to Map projection
    assert getattr(err.value, "error_code", None) is None


@pytest.mark.unit
def test_las_palmas_needs_the_exception() -> None:
    region = _box(-15.43, 28.12)
    with pytest.raises(MetricCrsError):
        check_metric_crs("EPSG:5635", region)
    accepted = check_metric_crs("EPSG:5635", region, accept_distortion=True)
    assert accepted == pytest.approx(0.036, rel=0.05)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("crs", "region", "says"),
    [
        ("EPSG:3857", _LONDON, "true to scale"),  # 61 %
        ("EPSG:3832", box(-30.1, -0.1, -29.9, 0.1), "does not cover this region"),
    ],
    ids=["web-mercator", "seam"],
)
def test_exception_has_a_ceiling(crs: str, region: Polygon, says: str) -> None:
    with pytest.raises(MetricCrsError, match=says) as err:
        check_metric_crs(crs, region, accept_distortion=True)
    if says == "true to scale":
        assert "(limit 4.0%)" in str(err.value)


@pytest.mark.unit
def test_parts_holes_and_close_vertices_do_not_matter() -> None:
    a = Polygon(
        [(12, 55), (12 + 1e-13, 55), (12.1, 55), (12.1, 55.1), (12, 55.1)],
        holes=[[(12.04, 55.04), (12.06, 55.04), (12.06, 55.06), (12.04, 55.06)]],
    )
    region = MultiPolygon([a, box(12.2, 55.0, 12.3, 55.1)])
    assert check_metric_crs("EPSG:32633", region) <= 0.005


@pytest.mark.unit
def test_resolve_only_picks_and_checks_units() -> None:
    assert resolve_metric_crs(_box(-79.38, 43.65), "EPSG:3978") == "EPSG:3978"


@pytest.mark.unit
@pytest.mark.parametrize("crs", ["EPSG:4326", "EPSG:2263"])
def test_units_are_refused_before_anything_is_measured(crs: str) -> None:
    with pytest.raises(ValueError, match="metre"):
        resolve_metric_crs(_box(-74, 40.7), crs)
    with pytest.raises(ValueError, match="metre"):
        check_metric_crs(crs, _box(-74, 40.7), accept_distortion=True)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("EPSG:32628", "EPSG:32628"),
        ("epsg:32628", "EPSG:32628"),
        (" EPSG:32628 ", "EPSG:32628"),
        ("EPSG:5635", "EPSG:5635"),  # north listed first
        ("EPSG:3035", "EPSG:3035"),
    ],
)
def test_a_projection_code_is_returned_in_its_normal_form(
    typed: str, stored: str
) -> None:
    assert validate_metric_crs(typed) == stored


@pytest.mark.unit
@pytest.mark.parametrize(
    "crs",
    [
        "ESRI:102008",
        "urn:ogc:def:crs:EPSG::32628",
        "EPSG:32628+5773",
        "EPSG:7415",  # one code for a projection and a height
        "EPSG:032628",
        "EPSG:2065",  # south, west
        "EPSG:2053",  # west, south
        "EPSG:3413",  # polar: south, south
        "EPSG:2263",  # feet
        "EPSG:4326",
        "EPSG:999999",
    ],
)
def test_only_an_epsg_projection_in_metres_east_and_north_is_accepted(crs: str) -> None:
    with pytest.raises(ValueError, match=r"^aggregation\.grid_crs ") as err:
        validate_metric_crs(crs, setting="aggregation.grid_crs")
    assert "an EPSG code of a projected system in metres, x east, y north" in str(
        err.value
    )


@pytest.mark.unit
def test_domain_reaches_past_the_region() -> None:
    region = _box(12.57, 55.68, half=0.05)
    domain = measurement_domain(region, 3600.0)
    assert domain.contains(region)
    # 3.6 km is about 0.057 deg of longitude there
    assert domain.bounds[0] < region.bounds[0] - 0.04


@pytest.mark.unit
def test_the_picked_zone_passes_at_and_across_its_edge_on_the_equator() -> None:
    """UTM's scale is 0.9996 on its central meridian and about 1.001 three degrees
    off it at the equator, the worst place for it; a region across a zone edge
    sees a little more at its far corner (1.0015 at 3.5°)."""
    at_edge = box(5.4, -0.3, 6.0, 0.3)  # zone 31, up to 3° east of its 3°E meridian
    across = box(5.5, -0.5, 6.5, 0.5)  # centre on 6°E: zone 32, far corner 3.5° off
    for region in (at_edge, across):
        check_metric_crs(_auto_utm_crs(region), region)


@pytest.mark.unit
@given(
    lon=st.floats(-180.0, 179.0),
    lat=st.floats(-79.0, 78.0),
    width=st.floats(0.005, 1.0),
    height=st.floats(0.005, 1.0),
)
def test_the_zone_the_app_picks_is_never_refused_for_a_city_sized_region(
    lon: float, lat: float, width: float, height: float
) -> None:
    """Whatever UTM zone the app picks when ``metric_crs`` is empty is also accepted
    when a project names it, for any region up to a degree on a side."""
    region = box(lon, lat, min(lon + width, 180.0), lat + height)
    check_metric_crs(_auto_utm_crs(region), region)


# ---- coerce_to_polygonal -----------------------------------------


@pytest.mark.unit
def test_coerce_unions_multiple_polygon_parts() -> None:
    a = box(0.0, 0.0, 1.0, 1.0)
    b = box(2.0, 2.0, 3.0, 3.0)
    line = LineString([(5.0, 5.0), (6.0, 6.0)])
    result = coerce_to_polygonal(GeometryCollection([a, b, line]), context="x")
    assert result.geom_type == "MultiPolygon"
    assert result.equals(a.union(b))


@pytest.mark.unit
def test_coerce_without_polygon_raises() -> None:
    gc = GeometryCollection([LineString([(0.0, 0.0), (1.0, 1.0)]), Point(2.0, 2.0)])
    with pytest.raises(ValueError, match="no polygonal area"):
        coerce_to_polygonal(gc, context="ctx-label")


@pytest.mark.unit
def test_validate_lonlat_bounds_reports_context() -> None:
    with pytest.raises(ValueError, match="custom context.*outside valid"):
        validate_lonlat_bounds(
            box(400000.0, 5000000.0, 401000.0, 5001000.0),
            context="custom context",
        )


# ---- read_polygon_from_file --------------------------------------


@pytest.mark.unit
def test_file_without_crs_metadata_uses_default_source_crs_4326(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gdf = gpd.GeoDataFrame({"x": [1]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs=None)
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    poly = read_polygon_from_file("/fake.gpkg", None, None)
    assert poly.equals(box(0.0, 0.0, 1.0, 1.0))  # label-only, no transform


@pytest.mark.unit
def test_crsless_file_records_source_crs_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gdf = gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(0.0, 0.0, 1000.0, 1000.0)], crs=None
    )
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    roi = resolve_roi(FileSpec(path="/fake.gpkg", source_crs="EPSG:3857"))
    assert all(0.0 <= edge < 0.02 for edge in roi.geometry.bounds)
    assert roi.provenance["source_kind"] == "file"
    assert roi.provenance["declared_file_crs"] is None
    assert roi.provenance["source_crs"] == "EPSG:3857"
    assert roi.provenance["source_crs_used"] is True
    assert roi.provenance["output_crs"] == "EPSG:4326"


@pytest.mark.unit
def test_file_embedded_crs_records_declared_crs_provenance(tmp_path: Path) -> None:
    path = tmp_path / "embedded_3857.gpkg"
    gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(0.0, 0.0, 1000.0, 1000.0)], crs="EPSG:3857"
    ).to_file(path, driver="GPKG")
    roi = resolve_roi(FileSpec(path=str(path), source_crs="EPSG:4326"))
    assert roi.geometry.bounds[2] < 0.02  # the file's CRS wins over the hint
    assert roi.provenance["declared_file_crs"] == "EPSG:3857"
    assert roi.provenance["source_crs"] is None
    assert roi.provenance["source_crs_used"] is False


# ---- where-filter safe grammar -----------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "expr",
    [
        '@__import__("os").system("echo pwned")',  # @-local + call
        'name.str.contains("x")',  # attribute + call
        "pop.__class__",  # dunder attribute
        "1 ** (10 ** 9)",  # arithmetic (pow) — DoS / not a comparison
        "`my col` == 1",  # backtick column (not plain identifier)
        "",  # empty
    ],
)
def test_validate_where_rejects_unsafe_constructs(expr: str) -> None:
    with pytest.raises(ValueError, match="where filter"):
        validate_where_expression(expr)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("expr", "reason"),
    [("a.b == 1", "Attribute is not allowed"), ("a ==", "invalid syntax")],
)
def test_an_invalid_where_is_typed_with_its_reason(expr: str, reason: str) -> None:
    """Callers word the refusal from the fields; ``str()`` stays the region's."""
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        validate_where_expression(expr)
    assert refused.value.kind in ("syntax", "construct")
    assert refused.value.where == expr
    assert refused.value.reason == reason


@pytest.mark.unit
def test_read_file_rejects_injection_before_reading(tmp_path: Path) -> None:
    # An unsafe filter fails on the grammar check, NOT after reading the file
    # (the file here is never created — read would FileNotFoundError if reached).
    missing = tmp_path / "never_read.gpkg"
    with pytest.raises(ValueError, match="disallowed construct|not a valid"):
        read_polygon_from_file(str(missing), None, 'name.str.contains("x")')


@pytest.mark.unit
def test_multi_row_file_unions(tmp_path: Path) -> None:
    path = tmp_path / "multi.gpkg"
    _write_gpkg(path, [box(0.0, 0.0, 1.0, 1.0), box(2.0, 2.0, 3.0, 3.0)])
    poly = read_polygon_from_file(str(path), None, None)
    assert poly.geom_type == "MultiPolygon"


@pytest.mark.unit
def test_named_layer_read(tmp_path: Path) -> None:
    path = tmp_path / "ml.gpkg"
    gpd.GeoDataFrame(
        {"n": ["a"]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_a")
    gpd.GeoDataFrame(
        {"n": ["b"]}, geometry=[box(5.0, 5.0, 6.0, 6.0)], crs="EPSG:4326"
    ).to_file(path, driver="GPKG", layer="layer_b")
    poly = read_polygon_from_file(str(path), "layer_b", None)
    assert poly.equals(box(5.0, 5.0, 6.0, 6.0))


@pytest.mark.unit
def test_invalid_source_crs_for_crsless_file_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gdf = gpd.GeoDataFrame({"x": [1]}, geometry=[box(0.0, 0.0, 1.0, 1.0)], crs=None)
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    with pytest.raises(Exception, match="NOT_A_CRS|Invalid projection|crs"):
        read_polygon_from_file("/fake.gpkg", None, None, source_crs="NOT_A_CRS")


# ---- wkt / geojson builders --------------------------------------


@pytest.mark.unit
def test_geometry_from_wkt_reprojects() -> None:
    # A ~1km box in EPSG:3857 near origin → tiny degrees near (0,0).
    poly = geometry_from_wkt(
        "POLYGON((0 0,1000 0,1000 1000,0 1000,0 0))", crs="EPSG:3857"
    )
    assert poly.bounds[2] < 0.02


@pytest.mark.unit
def test_geometry_from_wkt_rejects_invalid_final_lonlat_bounds() -> None:
    with pytest.raises(ValueError, match="outside valid lon/lat ranges"):
        geometry_from_wkt(
            "POLYGON((400000 5000000,401000 5000000,401000 5001000,"
            "400000 5001000,400000 5000000))"
        )


@pytest.mark.unit
def test_geometry_from_wkt_non_polygon_fails() -> None:
    with pytest.raises(ValueError, match="no polygonal area"):
        geometry_from_wkt("POINT(0 0)")


@pytest.mark.unit
def test_geometry_from_geojson_feature_collection() -> None:
    fc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                },
            },
            {
                "type": "Feature",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[2, 2], [3, 2], [3, 3], [2, 3], [2, 2]]],
                },
            },
        ],
    }
    poly = geometry_from_geojson(fc)
    assert poly.geom_type == "MultiPolygon"
    assert abs(poly.area - 2.0) < 1e-9


@pytest.mark.unit
def test_geometry_from_geojson_rejects_invalid_final_lonlat_bounds() -> None:
    g = {
        "type": "Polygon",
        "coordinates": [
            [
                [400000, 5000000],
                [401000, 5000000],
                [401000, 5001000],
                [400000, 5001000],
                [400000, 5000000],
            ]
        ],
    }
    with pytest.raises(ValueError, match="outside valid lon/lat ranges"):
        geometry_from_geojson(g)


@pytest.mark.unit
def test_geometry_from_geojson_empty_feature_collection_fails() -> None:
    with pytest.raises(ValueError, match="no geometries"):
        geometry_from_geojson({"type": "FeatureCollection", "features": []})


@pytest.mark.unit
def test_geometry_from_geojson_feature_without_geometry_fails() -> None:
    with pytest.raises(Exception, match="geometry|None"):
        geometry_from_geojson({"type": "Feature", "geometry": None})


# ---- require_osm_pin_pair -----------------------------------------


@pytest.mark.unit
def test_require_osm_pin_pair() -> None:
    require_osm_pin_pair(None, None)  # ok
    require_osm_pin_pair("relation", 1)  # ok
    with pytest.raises(ValueError, match="BOTH"):
        require_osm_pin_pair("relation", None)
    with pytest.raises(ValueError, match="BOTH"):
        require_osm_pin_pair(None, 1)


@pytest.mark.unit
@pytest.mark.parametrize(
    "bbox, match",
    [
        ((1.0, 0.0, 0.0, 1.0), "lon_min < lon_max"),
        ((-181.0, 0.0, 1.0, 1.0), "longitudes"),
        ((0.0, -91.0, 1.0, 1.0), "latitudes"),
    ],
)
def test_require_valid_lonlat_bbox_rejects_invalid_bounds(
    bbox: tuple[float, float, float, float], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        require_valid_lonlat_bbox(bbox)


# ---- resolve_roi --------------------------------------------------


@pytest.mark.unit
def test_resolve_bounds() -> None:
    roi = resolve_roi(BoundsSpec(bbox=(0.0, 0.0, 1.0, 1.0)))
    assert roi.geometry.equals(box(0.0, 0.0, 1.0, 1.0))
    assert roi.crs == "EPSG:4326"
    assert roi.provenance == {
        "source_kind": "bounds",
        "bbox": [0.0, 0.0, 1.0, 1.0],
        "output_crs": "EPSG:4326",
    }
    assert roi.raw_bytes is None
    assert roi.bounds == (0.0, 0.0, 1.0, 1.0)
    assert roi.geojson["type"] == "Polygon"


@pytest.mark.unit
def test_resolve_bounds_reprojects_non_4326() -> None:
    roi = resolve_roi(BoundsSpec(bbox=(0.0, 0.0, 1000.0, 1000.0), crs="EPSG:3857"))
    assert roi.geometry.bounds[2] < 0.02


@pytest.mark.unit
def test_resolve_bounds_rejects_invalid_final_lonlat_bounds() -> None:
    with pytest.raises(ValueError, match="outside valid lon/lat ranges"):
        resolve_roi(BoundsSpec(bbox=(400000.0, 5000000.0, 401000.0, 5001000.0)))


@pytest.mark.unit
def test_resolve_wkt_and_geojson() -> None:
    square = box(0.0, 0.0, 1.0, 1.0)
    assert resolve_roi(WKTSpec(wkt="POLYGON((0 0,1 0,1 1,0 1,0 0))")).geometry.equals(
        square
    )
    g = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
    assert resolve_roi(GeoJSONSpec(geojson=g)).geometry.equals(square)


@pytest.mark.unit
def test_resolve_place_with_fake_geocoder() -> None:
    fake = FakeGeocodingService(
        make_geocode_result(display_name="Las Palmas", country_code="ES")
    )
    roi = resolve_roi(PlaceSpec(query="Las Palmas", country_code="ES"), geocoder=fake)
    assert roi.geometry.equals(box(0.0, 0.0, 1.0, 1.0))
    assert roi.provenance["source_kind"] == "place"
    assert roi.provenance["display_name"] == "Las Palmas"
    assert roi.provenance["country_code"] == "ES"
    assert roi.provenance["licence"] == "ODbL"
    assert roi.raw_bytes is not None
    assert fake.calls[0]["query"] == "Las Palmas"
    assert fake.calls[0]["country_code"] == "ES"


@pytest.mark.unit
def test_resolve_place_rejects_invalid_final_lonlat_bounds() -> None:
    invalid = {
        "type": "Polygon",
        "coordinates": [
            [
                [400000, 5000000],
                [401000, 5000000],
                [401000, 5001000],
                [400000, 5001000],
                [400000, 5000000],
            ]
        ],
    }
    fake = FakeGeocodingService(make_geocode_result(geojson_geometry=invalid))
    with pytest.raises(ValueError, match="outside valid lon/lat ranges"):
        resolve_roi(PlaceSpec(query="Projected place"), geocoder=fake)


@pytest.mark.unit
def test_resolve_place_without_geocoder_raises() -> None:
    with pytest.raises(ROIError, match="needs a geocoder"):
        resolve_roi(PlaceSpec(query="Nowhere"))


# ---- the region's edges --------------------------------------------


@pytest.mark.unit
def test_a_long_edge_is_the_same_line_in_every_crs() -> None:
    """A box's side reprojected by its corners is a chord: 58 m from the parallel it
    stands for on this one at London, in UTM 30N."""
    region = resolve_roi(BoundsSpec(bbox=(-0.45, 51.35, 0.25, 51.65))).geometry
    utm = _auto_utm_crs(region)
    by_its_vertices = reproject(region, src_crs="EPSG:4326", dst_crs=utm)
    every_metre = reproject(
        shapely.segmentize(region, max_segment_length=1e-5),
        src_crs="EPSG:4326",
        dst_crs=utm,
    )
    off = shapely.distance(
        shapely.points(shapely.get_coordinates(every_metre)), by_its_vertices.boundary
    )
    assert off.max() < 0.1
    assert region.bounds == (-0.45, 51.35, 0.25, 51.65)


@pytest.mark.unit
def test_a_boundary_with_short_edges_keeps_its_coordinates() -> None:
    # A repeated vertex too: densifying would drop it, and change the region's identity.
    ring = [[0.0, 0.0], [0.009, 0.0], [0.009, 0.0], [0.009, 0.003], [0.0, 0.0]]
    region = resolve_roi(
        GeoJSONSpec(geojson={"type": "Polygon", "coordinates": [ring]})
    ).geometry
    assert region.wkb == Polygon(ring).wkb


# ---- the 180° meridian --------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "region",
    [
        # Taveuni, Fiji: one island in two parts, 359.8° apart by their bounds.
        MultiPolygon(
            [box(179.8, -17.0, 179.9, -16.7), box(-179.9, -17.0, -179.8, -16.7)]
        ),
        box(179.7, -17.0, 179.99, -16.7),
        box(179.981, 0.0, 179.99, 0.009),
        box(-179.99, -17.0, -179.7, -16.7),
        # Parts far from 180° that only a path across it joins.
        MultiPolygon(
            [box(170.0, -17.0, 171.0, -16.0), box(-171.0, -17.0, -170.0, -16.0)]
        ),
    ],
)
def test_a_region_at_the_180_meridian_is_refused(region: Any) -> None:
    spec = GeoJSONSpec(geojson=mapping(region))
    with pytest.raises(ROIError, match="180° meridian"):
        resolve_roi(spec, buffer_m=1600.0)


@pytest.mark.unit
def test_a_region_a_degree_from_the_180_meridian_is_accepted() -> None:
    region = resolve_roi(BoundsSpec(bbox=(178.7, -17.0, 179.0, -16.7)), buffer_m=1600.0)
    assert region.bounds[2] > 179.0


@pytest.mark.unit
@pytest.mark.parametrize("width", [0.05, 0.1, 0.3, 0.7])
def test_a_boundary_already_cut_is_not_cut_again(width: float) -> None:
    # A piece of 0.01° comes out a rounding longer than 0.01°.
    region = densify_region(box(0.0, 51.0, width, 51.0 + width))
    assert densify_region(region).wkb == region.wkb


# ---- buffer_polygon -----------------------------------------------


@pytest.mark.unit
def test_buffer_polygon_zero_is_noop() -> None:
    geom = box(-15.5, 28.0, -15.3, 28.2)
    assert buffer_polygon(geom, 0.0) is geom
    assert buffer_polygon(geom, -10.0) is geom


@pytest.mark.unit
def test_auto_utm_crs_picks_sane_zone() -> None:
    # Las Palmas (~28N, 15W) → UTM zone 28N → EPSG:32628.
    assert _auto_utm_crs(box(-15.5, 28.0, -15.3, 28.2)) == "EPSG:32628"
    # Southern hemisphere uses the 327xx band.
    assert _auto_utm_crs(box(150.0, -34.0, 151.0, -33.0)) == "EPSG:32756"


@pytest.mark.unit
def test_auto_utm_crs_clamps_antimeridian_to_zone_60() -> None:
    # A centroid at exactly +180° must not produce the non-existent zone 61
    # (EPSG:32661); it clamps to zone 60 and stays a real, usable CRS.
    import pyproj

    crs = _auto_utm_crs(box(179.9, -1.0, 180.0, 1.0))
    assert crs in ("EPSG:32660", "EPSG:32760")
    pyproj.CRS.from_user_input(crs)  # raises if the code is invalid


@pytest.mark.unit
def test_buffer_polygon_explicit_crs_matches_auto_utm() -> None:
    geom = box(-15.5, 28.0, -15.3, 28.2)
    auto = buffer_polygon(geom, 1000.0)
    explicit = buffer_polygon(geom, 1000.0, crs="EPSG:32628")
    assert auto.equals_exact(explicit, tolerance=1e-9)


@pytest.mark.unit
def test_resolve_roi_buffer_m_enlarges_and_records_provenance() -> None:
    base = resolve_roi(BoundsSpec(bbox=(-15.5, 28.0, -15.3, 28.2)))
    buffered = resolve_roi(BoundsSpec(bbox=(-15.5, 28.0, -15.3, 28.2)), buffer_m=1600.0)
    assert buffered.geometry.area > base.geometry.area
    assert buffered.provenance["buffer_m"] == 1600.0


@pytest.mark.unit
def test_analysis_region_overlap_evaluate_matches_scalar_fraction_and_area() -> None:
    # evaluate() must return, cell-for-cell, exactly what the scalar path produces:
    # fraction() for the overlap and geodesic_area_km2() for the stamped area. It is
    # the correctness contract behind the vectorised loader's byte-parity.
    from ghsci.roi._geometry import AnalysisRegionOverlap, geodesic_area_km2

    region = box(0.0, 0.0, 2.0, 2.0)
    overlap = AnalysisRegionOverlap(region)
    cells = [
        box(0.5, 0.5, 1.5, 1.5),  # fully inside
        box(3.0, 3.0, 4.0, 4.0),  # fully outside
        box(1.5, 1.5, 2.5, 2.5),  # straddles the corner (boundary)
        box(0.0, 0.0, 1.0, 1.0),  # shares region edges (covered, not "contained")
    ]

    fractions, areas = overlap.evaluate(cells)

    assert fractions == [overlap.fraction(c) for c in cells]
    assert areas == [geodesic_area_km2(c) for c in cells]
    # sanity on the classification the fast paths take
    assert fractions[0] == 1.0
    assert fractions[1] == 0.0
    assert 0.0 < fractions[2] < 1.0
    assert fractions[3] == 1.0


@pytest.mark.unit
def test_analysis_region_overlap_evaluate_raises_on_zero_area_cell() -> None:
    from ghsci.roi._geometry import AnalysisRegionOverlap

    overlap = AnalysisRegionOverlap(box(0.0, 0.0, 2.0, 2.0))
    with pytest.raises(ValueError, match="zero geodesic area"):
        overlap.evaluate([LineString([(0.0, 0.0), (1.0, 1.0)])])


@pytest.mark.unit
def test_a_boundary_vertex_on_a_cell_edge_is_not_a_crs_error() -> None:
    """Rome, Georgia: a 100 m UTM cell whose study-area boundary has a vertex ~5 mm
    inside its south edge. The overlap measures 1 + 2.4e-7 of the cell (geodesic
    edges through the extra vertices), while the sliver left outside is 1.2e-8 of
    it. That is geometry, not a CRS mix-up: the cell counts as covered."""
    import shapely

    from ghsci.roi._geometry import AnalysisRegionOverlap

    cell = shapely.from_wkt(
        "POLYGON ((-85.1531822403156 34.212015254988934, "
        "-85.15316256925021 34.212916645826894, -85.15424758245773 34.21293298342949, "
        "-85.1542672419824 34.212031592041974, -85.1531822403156 34.212015254988934))"
    )
    region = shapely.Polygon(
        [
            (-85.153295, 34.212017),
            (-85.15389, 34.211967),
            (-85.1550, 34.2115),
            (-85.1550, 34.2140),
            (-85.1520, 34.2140),
            (-85.1520, 34.2115),
        ]
    )
    overlap = AnalysisRegionOverlap(region)

    assert not region.covers(cell)
    assert overlap.fraction(cell) == 1.0


@pytest.mark.unit
def test_a_fraction_materially_above_one_is_still_an_error() -> None:
    """A cell area that is badly wrong (a cell measured in the wrong CRS, say) is
    what the guard is for."""
    from ghsci.roi._geometry import AnalysisRegionOverlap, geodesic_area_km2

    overlap = AnalysisRegionOverlap(box(0.0, 0.0, 2.0, 2.0))
    cell = box(1.5, 1.5, 2.5, 2.5)
    with pytest.raises(ValueError, match="materially outside"):
        overlap.fraction_given_area(cell, geodesic_area_km2(cell) / 7)


# ---- batched densify + reprojection ---------------------------------

_MOLLWEIDE = "ESRI:54009"


def _mollweide_lattice(n: int = 40) -> list[Any]:
    """A block of 100 m Mollweide cells, the shape the grid paths reproject."""
    x0, y0, size = -1_121_000.0, 3_260_000.0, 100.0
    side = int(n**0.5)
    return [
        box(
            x0 + c * size,
            y0 - (r + 1) * size,
            x0 + (c + 1) * size,
            y0 - r * size,
        )
        for r in range(side)
        for c in range(side)
    ]


@pytest.mark.unit
def test_batched_densified_reprojection_matches_the_scalar_helper() -> None:
    """The batch is the loop, vertex for vertex.

    A cell's EPSG:4326 footprint is what gets stored as ``geometry_wkb_hex`` and
    what ``area_km2`` measures, so "close enough" is not a passing answer here —
    a batched path that merely approximated the scalar one would restate every
    stored geometry in the database. Compared on WKB, which is the form that is
    actually persisted.
    """
    import shapely

    from ghsci.roi._geometry import to_4326_densified, to_4326_densified_many

    cells = _mollweide_lattice()
    for max_segment_m in (25.0, None):
        scalar = [
            to_4326_densified(c, source_crs=_MOLLWEIDE, max_segment_m=max_segment_m)
            for c in cells
        ]
        batched = to_4326_densified_many(
            cells, source_crs=_MOLLWEIDE, max_segment_m=max_segment_m
        )
        assert [shapely.to_wkb(g) for g in batched] == [
            shapely.to_wkb(g) for g in scalar
        ], f"batched reprojection drifted from the scalar helper at {max_segment_m=}"


@pytest.mark.unit
def test_batched_reprojection_does_not_mutate_its_input() -> None:
    """``shapely.set_coordinates`` replaces the slots of the array it is handed.

    The grid paths reuse the very cells they pass in — afterwards, still in the
    grid's CRS, to allocate from the raster — so reprojecting them in place would
    be silent and total. Immutable geometries make this safe today; the test is
    what keeps it that way if the batch ever reaches for an in-place API.
    """
    import numpy as np
    import shapely

    from ghsci.roi._geometry import to_4326_densified_many

    # Both container kinds: a list is what the grid paths pass today, an ndarray
    # is what `set_coordinates` would overwrite the slots of.
    for as_array in (False, True):
        for max_segment_m in (25.0, None):
            cells = _mollweide_lattice()
            given = np.array(cells, dtype=object) if as_array else cells
            before = [shapely.to_wkb(c) for c in cells]
            to_4326_densified_many(
                given, source_crs=_MOLLWEIDE, max_segment_m=max_segment_m
            )
            assert [shapely.to_wkb(c) for c in given] == before, (
                f"input was reprojected in place at {max_segment_m=}, {as_array=}"
            )


@pytest.mark.unit
def test_batched_reprojection_passes_a_4326_source_through_untouched() -> None:
    from ghsci.roi._geometry import to_4326_densified_many

    cells = [box(0.0, 0.0, 1.0, 1.0), box(2.0, 2.0, 3.0, 3.0)]
    out = to_4326_densified_many(cells, source_crs="EPSG:4326", max_segment_m=0.1)
    assert [g is c for g, c in zip(out, cells, strict=True)] == [True, True]


@pytest.mark.unit
def test_batched_reprojection_of_nothing_is_nothing() -> None:
    from ghsci.roi._geometry import to_4326_densified_many, transform_densified

    assert to_4326_densified_many([], source_crs=_MOLLWEIDE, max_segment_m=25.0) == []
    assert (
        transform_densified([], transform=lambda x, y: (x, y), max_segment_m=None) == []
    )


@pytest.mark.unit
def test_transform_densified_matches_shapely_ops_transform() -> None:
    """The arbitrary-target form, against the per-geometry call it replaces."""
    import shapely
    import shapely.ops as sops

    from ghsci.roi._geometry import transform_densified
    from ghsci.spatial.geo import transformer

    to_utm = transformer(_MOLLWEIDE, "EPSG:32628").transform
    cells = _mollweide_lattice()
    scalar = [
        sops.transform(to_utm, shapely.segmentize(c, max_segment_length=12.5))
        for c in cells
    ]
    batched = transform_densified(cells, transform=to_utm, max_segment_m=12.5)
    assert [shapely.to_wkb(g) for g in batched] == [shapely.to_wkb(g) for g in scalar]


# ---- geodesic area does not depend on ring winding -------------------------

_SHELL = [
    (-15.5, 28.0),
    (-15.3, 28.0),
    (-15.3, 28.2),
    (-15.5, 28.2),
]  # counter-clockwise
_HOLE_CLOCKWISE = [(-15.45, 28.05), (-15.45, 28.15), (-15.35, 28.15), (-15.35, 28.05)]


def test_geodesic_area_removes_a_hole_whatever_its_winding() -> None:
    """OGC validity does not fix winding. pyproj signs each ring by it and adds
    them, so a hole wound like its shell used to ADD its area (544 km² against the
    correct 327), and a region given as WKT or one GeoJSON polygon reaches here
    as written."""
    from shapely.geometry import Polygon

    from ghsci.roi._geometry import geodesic_area_km2

    conventional = Polygon(_SHELL, [_HOLE_CLOCKWISE])
    same_winding = Polygon(_SHELL, [_HOLE_CLOCKWISE[::-1]])
    assert conventional.is_valid and same_winding.is_valid

    expected = geodesic_area_km2(Polygon(_SHELL)) - geodesic_area_km2(
        Polygon(_HOLE_CLOCKWISE)
    )
    assert geodesic_area_km2(conventional) == pytest.approx(expected)
    assert geodesic_area_km2(same_winding) == pytest.approx(expected)


def test_geodesic_area_adds_multipart_regions_whatever_each_part_s_winding() -> None:
    """Parts of opposite winding used to cancel (a valid region measured 0 km², so
    `pop_per_sqkm` silently emitted no row)."""
    from shapely.geometry import MultiPolygon, Polygon

    from ghsci.roi._geometry import geodesic_area_km2

    west = Polygon(_SHELL)
    east = Polygon([(-15.9, 28.0), (-15.7, 28.0), (-15.7, 28.2), (-15.9, 28.2)])
    east_reversed = Polygon(list(east.exterior.coords)[::-1])

    together = geodesic_area_km2(west) + geodesic_area_km2(east)
    assert geodesic_area_km2(MultiPolygon([west, east])) == pytest.approx(together)
    assert geodesic_area_km2(MultiPolygon([west, east_reversed])) == pytest.approx(
        together
    )


def test_a_self_intersecting_region_is_repaired_once_and_says_so() -> None:
    """Every reader accepts a self-intersecting ring, whose raw area is the signed sum
    of its lobes. The grid's overlap fractions are measured against the repaired
    polygon, so measuring the region's area on the raw ring put regional density at
    about 2x. The region is now one valid polygon for every consumer."""
    import shapely.geometry

    from ghsci.roi import GeoJSONSpec, resolve_roi
    from ghsci.roi._geometry import geodesic_area_km2

    bow_tie = shapely.geometry.Polygon(
        [(-15.45, 28.10), (-15.40, 28.15), (-15.40, 28.10), (-15.45, 28.13)]
    )
    assert not bow_tie.is_valid

    roi = resolve_roi(GeoJSONSpec(geojson=shapely.geometry.mapping(bow_tie)))

    assert roi.geometry.is_valid
    assert geodesic_area_km2(roi.geometry) == pytest.approx(
        geodesic_area_km2(densify_region(shapely.make_valid(bow_tie)))
    )
    assert roi.provenance["repaired"] == "make_valid"


def _write_new_gpkg(path: Path, geoms: list, crs: str | None, **cols: Any) -> None:
    gpd.GeoDataFrame(cols, geometry=geoms, crs=crs).to_file(path, driver="GPKG")


def test_read_vector_features_keeps_rows_and_reprojects(tmp_path: Path) -> None:
    gdf = gpd.GeoDataFrame(
        geometry=[box(0, 0, 1, 1), box(2, 2, 3, 3)], crs="EPSG:4326"
    ).to_crs("EPSG:3857")
    path = tmp_path / "a.gpkg"
    gdf.to_file(path, driver="GPKG")
    result = read_vector_features(str(path), layer=None, where=None)
    assert len(result.frame) == 2
    assert result.frame.crs.to_epsg() == 4326
    assert result.declared_file_crs is not None
    assert result.source_crs_used is False


def test_read_vector_features_where_and_layer(tmp_path: Path) -> None:
    path = tmp_path / "c.gpkg"
    for name, kinds in (("a", ["x", "y"]), ("b", ["x", "y", "x"])):
        gpd.GeoDataFrame(
            {"kind": kinds},
            geometry=[box(i, 0, i + 1, 1) for i in range(len(kinds))],
            crs="EPSG:4326",
        ).to_file(path, layer=name, driver="GPKG")
    result = read_vector_features(str(path), layer="b", where="kind == 'x'")
    assert list(result.frame["kind"]) == ["x", "x"]


def test_read_vector_features_checks_the_polygons_inside_a_collection(
    tmp_path: Path,
) -> None:
    """A collection row keeps its polygons (``coerce_to_polygonal``), so their metre
    coordinates under the default source CRS fail the bounds check like a polygon's;
    the collection's stray point does not."""
    path = tmp_path / "gc.gpkg"
    collection = GeometryCollection(
        [box(240000, 1610000, 241000, 1611000), Point(0.5, 0.5)]
    )
    _write_new_gpkg(path, [collection], crs=None)
    with pytest.raises(SourceCrsBoundsError, match="source_crs"):
        read_vector_features(str(path), layer=None, where=None)

    in_range = tmp_path / "gc_ok.gpkg"
    _write_new_gpkg(
        in_range, [GeometryCollection([box(0, 0, 1, 1), Point(500, 500)])], crs=None
    )
    assert len(read_vector_features(str(in_range), layer=None, where=None).frame) == 1


def test_read_vector_features_bounds_error_says_whether_source_crs_was_used(
    tmp_path: Path,
) -> None:
    path = tmp_path / "m.gpkg"
    _write_new_gpkg(path, [box(240000, 1610000, 241000, 1611000)], crs=None)
    with pytest.raises(SourceCrsBoundsError, match="source_crs") as crsless:
        read_vector_features(str(path), layer=None, where=None)
    assert crsless.value.source_crs_used and crsless.value.declared_file_crs is None

    declared = tmp_path / "d.gpkg"
    _write_new_gpkg(declared, [box(240000, 1610000, 241000, 1611000)], crs="EPSG:4326")
    with pytest.raises(SourceCrsBoundsError, match="fix the file's coordinate") as e:
        read_vector_features(str(declared), layer=None, where=None)
    assert not e.value.source_crs_used and e.value.declared_file_crs == "EPSG:4326"
    assert "no CRS metadata" not in str(e.value)


def test_file_with_only_empty_geometries_reports_no_polygonal_area(
    tmp_path: Path,
) -> None:
    path = tmp_path / "e.gpkg"
    _write_new_gpkg(path, [Polygon(), Polygon()], crs="EPSG:4326")
    with pytest.raises(ValueError, match="no polygonal area"):
        read_polygon_from_file_with_provenance(str(path), None, None)


def test_stray_out_of_range_point_is_dropped_not_rejected(tmp_path: Path) -> None:
    path = tmp_path / "f.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1), Point(500, 500)], crs=None)
    result = read_polygon_from_file_with_provenance(str(path), None, None)
    assert result.geometry.equals(box(0, 0, 1, 1))


def test_read_vector_features_where_matching_nothing_raises(tmp_path: Path) -> None:
    path = tmp_path / "g.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", kind=["x"])
    with pytest.raises(ValueError, match="matched zero rows"):
        read_vector_features(str(path), layer=None, where="kind == 'z'")


def test_read_vector_features_where_on_an_unknown_column_is_typed(
    tmp_path: Path,
) -> None:
    """pandas raises ``UndefinedVariableError`` (a ``NameError``) for a column the
    file does not have; the shared reader turns it into a typed ``ValueError`` that
    carries the file's columns, so every caller answers it as a bad filter."""
    path = tmp_path / "u.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", kind=["x"], pop=[1])
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        read_vector_features(str(path), layer=None, where="missing == 1")
    assert isinstance(refused.value, ValueError)
    assert refused.value.kind == "unknown_column"
    assert (refused.value.where, refused.value.path) == ("missing == 1", str(path))
    assert refused.value.columns == ("kind", "pop")
    assert "It has: kind, pop." in str(refused.value)
    with pytest.raises(WhereError, match="names a column"):
        read_polygon_from_file_with_provenance(str(path), None, "missing == 1")


def test_read_vector_features_where_comparing_unlike_types_is_a_where_filter_error(
    tmp_path: Path,
) -> None:
    """pandas raises ``TypeError`` for ``pop > 'x'`` on a number column; the shared
    reader turns it into a typed ``ValueError`` whose ``str()`` is the region's."""
    path = tmp_path / "h.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", pop=[10])
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        read_vector_features(str(path), layer=None, where="pop > 'x'")
    assert refused.value.kind == "mismatch"
    assert refused.value.where == "pop > 'x'"
    assert refused.value.path == str(path)
    assert "Invalid comparison" in str(refused.value.reason)
    with pytest.raises(WhereError, match="ROI: where filter"):
        read_polygon_from_file_with_provenance(str(path), None, "pop > 'x'")


@pytest.mark.parametrize(
    ("where", "refused"),
    [
        ("pop > 0 and pop", True),
        ("pop > 1 and kind", True),
        ("flag and pop > 0", False),
        ("not flag", False),
        ("~(pop > 1)", False),
        ("(pop > 1) | (kind == 'a')", False),
        ("flag", False),
        ("~pop", True),
        ("(pop > 1) & kind", True),
        ("pop > 1 or True", False),
        ("pop > 1 and 'x'", True),
        ("(pop > 1 and kind) == True", True),
        ("(flag & pop) == 1", True),
        # pandas reads ``&`` / ``|`` as ``and`` / ``or``, below a comparison.
        ('admin_level >= 8 & country == "ES"', False),
        ('admin_level >= 8 | country == "FR"', False),
        ("flag & admin_level > 8", False),
        ("(pop & 4) > 0", True),
        ("(code & 4) > 0 or flag", True),
        ("not (pop > 1) and kind", True),
        ("pop > 1 and (kind == 'a' or pop)", True),
        ("[pop and flag] == [True]", True),
        ("pop > 1 & 2", True),
        # Accepted, as before: the rows must be the rows ``gdf.query`` selects.
        ("pop > 1 and not flag", False),
        ("1 < pop <= 4", False),
        ("1 <= pop < 4 < admin_level", False),
        ("pop in [1, 4]", False),
        ("pop not in (2,)", False),
        ("pop == [1, 2]", False),
        ("pop != [1, 2]", False),
        ("kind in ['a', 'b']", False),
        ("'a' == kind", False),
        ("'a' != kind", False),
        ("kind != ''", False),
        ("kind in 'a'", False),
        ("kind > 'a'", False),
        ("kind != country", False),
        ("country == ['ES']", False),
        ("pop in [admin_level, 4]", False),
        ("pop not in [admin_level, 4]", False),
        ("1 < pop in [code]", False),
        ("not (pop > 1) | flag", False),
        ("~flag | (pop == 2)", False),
        ("admin_level >= 8 & country == 'ES' | pop == 4", False),
        ("flag == True", False),
        ("flag != 1", False),
        ("flag and True", False),
        ("not not flag", False),
        ("pop < inf", False),
        ("pop > -inf and pop != None", False),
        ("index > 0", False),
        ("index in [0, 2]", False),
        ("(pop > 1) == flag", False),
        ("-pop < -1", False),
        ("+pop >= 2.5", False),
        ("pop > 1\n", False),
        ("pop > 1  # a note", False),
    ],
)
def test_read_vector_features_where_operands_must_be_conditions(
    tmp_path: Path, where: str, refused: bool
) -> None:
    """pandas evaluates ``and`` / ``&`` between a condition and a number column
    bitwise, and takes a text column by truthiness: each operand of a logical
    operator, and the whole filter, must itself be a true/false condition."""
    path = tmp_path / "ops.gpkg"
    _write_new_gpkg(
        path,
        [box(i, 0, i + 1, 1) for i in range(3)],
        crs="EPSG:4326",
        pop=[1, 2, 4],
        kind=["a", "", "b"],
        flag=[True, False, True],
        admin_level=[9, 8, 7],
        country=["ES", "FR", "ES"],
        code=[1, 2, 5],
    )
    if not refused:
        kept = read_vector_features(str(path), layer=None, where=where).frame
        # The checker's grammar is pandas': the rows kept are the rows it selects.
        assert list(kept["pop"]) == list(gpd.read_file(path).query(where)["pop"])
        assert len(kept)
        return
    with pytest.raises(WhereError, match="ROI: where filter") as error:
        read_vector_features(str(path), layer=None, where=where)
    assert error.value.kind == "not_a_condition"
    assert "not a true/false condition" in str(error.value)


def test_region_filter_with_bit_operators_between_comparisons_loads(
    tmp_path: Path,
) -> None:
    """``a == 1 & b == 2`` is ``(a == 1) & (b == 2)`` to pandas: a region filter
    written that way loads, as it did before operands were checked."""
    path = tmp_path / "ab.gpkg"
    _write_new_gpkg(
        path,
        [box(0, 0, 1, 1), box(5, 5, 6, 6)],
        crs="EPSG:4326",
        a=[1, 1],
        b=[2, 3],
    )
    result = read_polygon_from_file_with_provenance(str(path), None, "a == 1 & b == 2")
    assert result.geometry.bounds == (0.0, 0.0, 1.0, 1.0)


def _every_dtype_frame() -> gpd.GeoDataFrame:
    """Columns of each dtype a reader can give a filter: numbers with gaps, pandas'
    nullable dtypes, ``float32``, text with gaps, objects, dates with and without a
    time zone."""
    import numpy as np
    import pandas as pd

    dates = ["2020-01-01", None, "2021-06-01", "2019-12-31", "2020-01-01", "2030-01-01"]
    return gpd.GeoDataFrame(
        {
            "pop": [1, 2, 4, 0, 7, -3],
            "f": [1.5, np.nan, 0.0, 2.0, -1.0, 4.0],
            "f32": np.array([0.1, 0.2, np.nan, 1.0, 2.5, 0.1], dtype="float32"),
            "nint": pd.array([1, None, 3, 0, 2, 1], dtype="Int64"),
            "nflt": pd.array([0.5, None, 1.0, 0.1, 2.0, 0.0], dtype="Float64"),
            "kind": pd.array(["a", "", None, "b", "a", "district"], dtype="str"),
            "obj": pd.Series(["a", 1, None, True, 2.5, "b"], dtype=object),
            "flag": [True, False, True, False, True, True],
            "nb": pd.array([True, None, False, True, False, None], dtype="boolean"),
            "date": pd.to_datetime(dates).astype("datetime64[ms]"),
            "tzdate": pd.to_datetime(dates).tz_localize("UTC"),
            "code": [0, 4, 5, 1, 6, 12],
        },
        geometry=[box(i, 0, i + 1, 1) for i in range(6)],
        crs="EPSG:4326",
    )


@pytest.mark.parametrize(
    "where",
    [
        "pop > 1",
        "f > 0",
        "f != 1.5",
        "f32 == 0.1",
        "0.1 == f32",
        "f32 < 1",
        "nint > 0",
        "nint != 1",
        "nint in [1, 3]",
        "nflt >= 0.5",
        "nb",
        "nb == True",
        "nb and pop > 0",
        "not nb or flag",
        "pop > 0 and not nb",
        "kind == 'a'",
        "kind != 'a'",
        "kind < 'b'",
        "kind in ['a', '']",
        "kind not in ['a']",
        "kind == None",
        "kind != None",
        "obj == 'a'",
        "obj in [1, 'b']",
        "obj != None",
        "date > '2020-01-01'",
        "date >= '2020-01-01' and date < '2021-01-01'",
        "date == '2020-01-01'",
        "date != None",
        "tzdate < '2020-06-01T00:00:00Z'",
        "code in [4, 12] or f32 > 2",
        "pop in [code, 7]",
        "-1 < pop <= 4 < code",
        "index >= 2 & kind == 'a' | flag & nint > 2",
        "(pop > 0) & ~(kind == '')",
    ],
)
def test_where_selects_the_rows_pandas_selected_on_every_dtype(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """The evaluator selects what ``DataFrame.eval`` (gaps as no match) selected,
    for each dtype: the rows ``read_vector_features`` kept before. ``query`` cannot
    be the oracle here: it refuses a mask with gaps (nullable dtypes)."""
    frame = _every_dtype_frame()
    monkeypatch.setattr(gpd, "read_file", lambda *_a, **_k: frame.copy())
    expected = frame.eval(where)
    expected = list(frame.index[expected.fillna(False).astype(bool)])
    try:
        kept = read_vector_features(str(tmp_path / "x.gpkg"), layer=None, where=where)
    except WhereError as refused:
        assert refused.kind == "matched_nothing" and expected == []
        return
    assert list(kept.frame.index) == expected


@pytest.mark.parametrize(
    ("where", "kind"),
    [
        ("kind is None", "construct"),
        ("kind is not None", "construct"),
        ("kind.str.len() > 1", "construct"),
        ("pop + 1 > 2", "construct"),
        ("pop ^ flag", "construct"),
        ("@pop > 1", "syntax"),
        ("pop >", "syntax"),
        ("pop > 1\nor flag", "syntax"),
        ("pop > 1\n# a note", "syntax"),
        ("kind in [obj]", "syntax"),
        ("kind not in (obj,)", "syntax"),
        ("missing > 1", "unknown_column"),
        ("columns == 'pop'", "unknown_column"),
        ("flag and missing", "unknown_column"),
        ("pop > 'x'", "mismatch"),
        ("date > 'soon'", "mismatch"),
        ("date > 0", "mismatch"),
        ("tzdate >= '2021-01-01'", "mismatch"),
        ("kind > 1", "mismatch"),
        ("pop > (1, 2)", "mismatch"),
        ("pop", "not_a_condition"),
        ("kind", "not_a_condition"),
        ("nint", "not_a_condition"),
        ("obj", "not_a_condition"),
        ("index", "not_a_condition"),
        ("inf", "not_a_condition"),
        ("True", "not_a_condition"),
        ("1 == 1", "not_a_condition"),
        ("pop and flag", "not_a_condition"),
        ("flag or kind", "not_a_condition"),
        ("not pop", "not_a_condition"),
        ("~kind", "not_a_condition"),
        ("(code & 4) > 0", "not_a_condition"),
        ("(pop and flag) == True", "not_a_condition"),
        ("pop > 1 and (kind == 'a' or obj)", "not_a_condition"),
        ("flag and 3", "not_a_condition"),
        ("True and not nb", "not_a_condition"),
        ("[pop or flag] == [1]", "not_a_condition"),
        ("pop > 100", "matched_nothing"),
    ],
)
def test_every_refused_where_is_refused_with_its_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str, kind: str
) -> None:
    """What the reader refused before, it still refuses: unsafe or invalid
    expressions, names that are no column, comparisons pandas could not make, parts
    that are no true/false condition (a number taken bitwise, a text by truthiness,
    a bit mask), and a list of one column after ``in``, which pandas lost."""
    frame = _every_dtype_frame()
    monkeypatch.setattr(gpd, "read_file", lambda *_a, **_k: frame.copy())
    with pytest.raises(WhereError) as refused:
        read_vector_features(str(tmp_path / "x.gpkg"), layer=None, where=where)
    assert refused.value.kind == kind
    assert str(refused.value).startswith("ROI: where filter ")
    assert refused.value.message("upload").startswith("The where filter ")


@pytest.mark.parametrize(
    "make",
    [
        lambda n: " or ".join(["(pop == 1)"] * n),
        lambda n: " & ".join(["pop == 1"] * n),
        lambda n: "not " * n + "flag",
        lambda n: "-" * (n - 1) + "pop > -5",
        lambda n: " < ".join(["pop"] * n) + " or flag",
    ],
)
def test_where_nested_past_the_depth_limit_is_too_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, make: Any
) -> None:
    """Each shape is ``WHERE_MAX_DEPTH`` deep at ``n = WHERE_MAX_DEPTH`` (pandas
    nested ``and`` / ``or`` of ``n`` parts ``n - 1`` deep): accepted there, too long
    one deeper."""
    frame = _every_dtype_frame()
    monkeypatch.setattr(gpd, "read_file", lambda *_a, **_k: frame.copy())
    path = str(tmp_path / "x.gpkg")
    try:
        read_vector_features(path, layer=None, where=make(WHERE_MAX_DEPTH))
    except WhereError as refused:
        assert refused.kind == "matched_nothing"
    with pytest.raises(WhereError) as deeper:
        read_vector_features(path, layer=None, where=make(WHERE_MAX_DEPTH + 1))
    assert deeper.value.kind == "too_long"


def test_where_messages_word_each_refusal_for_regions_and_uploads() -> None:
    """One table, both callers: each kind has a region message (``str()``) and an
    upload message, and only the region's names the setting and the file."""
    for kind in WHERE_MESSAGES:
        error = WhereError(
            kind,
            where="pop > 1",
            path="/data/areas.gpkg",
            reason="the reason",
            construct="Call",
            operand="pop",
            columns=("kind", "pop"),
        )
        region, upload = str(error), error.message("upload")
        assert region.startswith("ROI: where filter 'pop > 1' "), kind
        assert upload.startswith("The where filter 'pop > 1' "), kind
        assert "ROI" not in upload and "areas.gpkg" not in upload, kind


def test_respell_gdal_where_drops_a_comment() -> None:
    """``#`` is not GDAL SQL comment syntax, so the respeller drops it."""
    assert respell_gdal_where("name = 'A' # note") == "name == 'A'"


def test_read_vector_features_names_the_operand_that_is_not_a_condition(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ops.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", pop=[1])
    with pytest.raises(WhereError) as part:
        read_vector_features(str(path), layer=None, where="pop > 0 and pop")
    assert part.value.operand == "pop"
    assert "`pop` is not a true/false condition" in str(part.value)
    with pytest.raises(WhereError) as whole:
        read_vector_features(str(path), layer=None, where="pop")
    # The region's wording for a bare column is unchanged.
    assert whole.value.operand is None
    assert str(whole.value) == (
        f"ROI: where filter 'pop' cannot be evaluated on {str(path)!r} (it is not a "
        "true/false condition (e.g. `kind == 'district'`)). Write a comparison, such "
        "as `pop == 1` (a true/false column with blanks reads as numbers)."
    )


def _write_table_gpkg(path: Path, layer: str = "table") -> None:
    """A GeoPackage layer with attributes and no geometry (as QGIS saves its
    ``layer_styles``)."""
    import pandas as pd
    import pyogrio

    pyogrio.write_dataframe(
        pd.DataFrame({"styleName": ["x"]}), path, layer=layer, driver="GPKG"
    )


def test_read_vector_features_of_a_table_is_a_no_geometry_error(
    tmp_path: Path,
) -> None:
    path = tmp_path / "table.gpkg"
    _write_table_gpkg(path)
    with pytest.raises(NoGeometryError, match="ROI: ") as refused:
        read_vector_features(str(path), layer=None, where=None)
    assert refused.value.path == str(path)


def test_read_vector_features_names_the_number_column_to_write_instead(
    tmp_path: Path,
) -> None:
    """A true/false column with blanks reads back as numbers: the refusal of a number
    column as a condition says what to write, and why."""
    path = tmp_path / "num.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", flag=[1], kind=["a"])
    hint = "(a true/false column with blanks reads as numbers)"
    for where in ("flag", "flag and kind == 'a'"):
        with pytest.raises(WhereError) as number:
            read_vector_features(str(path), layer=None, where=where)
        assert number.value.number_column == "flag"
        assert "such as `flag == 1`" in str(number.value)
        assert hint in str(number.value)
    with pytest.raises(WhereError) as text:
        read_vector_features(str(path), layer=None, where="kind")
    assert text.value.number_column is None
    assert "such as kind == 'district'" in str(text.value)
    assert hint not in str(text.value)


def test_where_excerpt_keeps_at_most_80_characters_and_is_used_in_messages(
    tmp_path: Path,
) -> None:
    assert where_excerpt("pop > 1") == "'pop > 1'"
    assert where_excerpt("x" * 80) == repr("x" * 80)
    assert where_excerpt("x" * 81) == repr("x" * 80 + "\u2026")
    path = tmp_path / "long.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", pop=[1])
    where = " or ".join(["pop == 1"] * 2000)
    with pytest.raises(WhereError) as refused:
        read_vector_features(str(path), layer=None, where=where)
    assert refused.value.kind == "too_long"
    assert "Write a shorter filter." in str(refused.value)
    assert len(str(refused.value)) < 400
    assert where not in str(refused.value)
