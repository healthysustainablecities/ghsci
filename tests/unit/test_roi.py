"""Tier 2 — the reusable ``ghsci.roi`` module.

Covers the geometry helpers (``coerce_to_polygonal``, ``read_polygon_from_file``,
``geometry_from_wkt`` / ``geometry_from_geojson``), the ``require_osm_pin_pair``
validator, and ``resolve_roi`` over every source (bounds / file / place / wkt /
geojson). ``place`` uses an injected fake geocoder — no network.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import geopandas as gpd
import pytest
from hypothesis import given
from hypothesis import strategies as st
from shapely.geometry import GeometryCollection, LineString, Point, Polygon, box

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
    NoGeometryError,
    SourceCrsBoundsError,
    _auto_utm_crs,
    assert_crs_covers,
    buffer_polygon,
    coerce_to_polygonal,
    geometry_from_geojson,
    geometry_from_wkt,
    read_polygon_from_file_with_provenance,
    read_vector_features,
    resolve_metric_crs,
    validate_lonlat_bounds,
)
from ghsci.roi._where import (
    WHERE_MAX_DEPTH,
    WHERE_MESSAGES,
    WhereError,
    respell_gdal_where,
    validate_where_expression,
    where_excerpt,
)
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


# ---- assert_crs_covers (metric_crs ↔ region coverage guard) ------

_TURIN = box(7.60, 45.00, 7.75, 45.10)
_LAS_PALMAS = box(-15.47, 28.06, -15.33, 28.18)


@pytest.mark.unit
def test_assert_crs_covers_rejects_far_utm_zone() -> None:
    # Turin (7.7°E) in EPSG:32628 (UTM 28N, valid ~18°W..12°W) is THE bug behind the
    # "disconnected network": projecting there yields infinite coordinates. The error
    # must name the correct local zone (EPSG:32632).
    with pytest.raises(ValueError, match="EPSG:32632"):
        assert_crs_covers("EPSG:32628", _TURIN)


@pytest.mark.unit
def test_assert_crs_covers_passes_correct_utm_zone() -> None:
    assert_crs_covers("EPSG:32632", _TURIN)  # Turin's real zone → no raise


@pytest.mark.unit
def test_assert_crs_covers_measures_a_global_crs() -> None:
    # EPSG:3857's area of use is the whole world, so covering Turin proves nothing:
    # at 45°N it measures every distance 1.41 times too long. It is refused there,
    # naming the local zone (the resolver used to recommend it).
    with pytest.raises(ValueError, match="EPSG:32632"):
        assert_crs_covers("EPSG:3857", _TURIN)


@pytest.mark.unit
def test_assert_crs_covers_passes_las_palmas_in_28n() -> None:
    assert_crs_covers("EPSG:32628", _LAS_PALMAS)  # the correct zone for Las Palmas


# ---- the metric CRS measures the region true to scale ------------

_LONDON = box(-0.51, 51.28, 0.33, 51.69)
_BERGEN = box(5.20, 60.30, 5.45, 60.45)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("region", "utm"),
    [(_LONDON, "EPSG:32630"), (_BERGEN, "EPSG:32631")],
    ids=["london", "bergen"],
)
def test_web_mercator_is_refused_where_it_stretches_distances(
    region: Any, utm: str
) -> None:
    """Web Mercator is projected and in metres, so the unit check passed it, but it
    measures London 1.61 and Bergen 2.02 times too long: the 1600 m buffer, the
    sample-point spacing, the snapping gates and a 100 m grid all came out that much
    smaller on the ground. The refusal names the zone to use instead, carries the code
    the run-failure screen routes to Region on, and begins as every other refusal of
    the map projection does."""
    with pytest.raises(ValueError, match=f"Use the local UTM zone {utm}") as refused:
        resolve_metric_crs(region, "EPSG:3857")

    assert getattr(refused.value, "error_code", None) == "metric_crs_invalid"
    assert getattr(refused.value, "suggested_crs", None) == utm
    assert str(refused.value).startswith("metric_crs EPSG:3857 ")


@pytest.mark.unit
@pytest.mark.parametrize("crs", ["EPSG:8857", "EPSG:6933", "ESRI:54009"])
def test_a_world_equal_area_crs_is_refused_for_a_city(crs: str) -> None:
    """Equal area is not equal distance. In London, Equal Earth measures 0.889 along
    a meridian and 1.125 along a parallel, EASE-Grid 2.0 0.720 and 1.389, Mollweide
    0.930 and 1.076: a buffer comes out an ellipse and a square grid cell a rectangle."""
    with pytest.raises(ValueError, match="EPSG:32630"):
        resolve_metric_crs(_LONDON, crs)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("region", "crs"),
    [(_LONDON, "EPSG:32630"), (_BERGEN, "EPSG:32631")],
    ids=["london", "bergen"],
)
def test_a_city_s_own_utm_zone_is_accepted(region: Any, crs: str) -> None:
    # Greater London reaches 0.33°E, into zone 31's band, so its zone is measured at
    # that corner (scale 1.0001) rather than taken on trust.
    assert resolve_metric_crs(region, crs) == crs


@pytest.mark.unit
def test_bergen_s_norwegian_zone_measures_it_true_to_scale() -> None:
    """Norway maps Bergen (5.3°E) in zone 32, UTM's 32V exception; the app picks zone
    31, whose 6° band holds it. Zone 32 measures Bergen within 0.01 %, so the scale
    check passes it. What refuses it is the older coverage check: EPSG gives
    EPSG:32632 the area 6°E–12°E, and Bergen's centre is outside it."""
    from ghsci.roi._geometry import scale_distortion

    worst = scale_distortion("EPSG:32632", _BERGEN)
    assert worst.within_tolerance
    assert abs(worst.meridional_scale - 1.0) < 1e-3
    with pytest.raises(ValueError, match="does not cover this region"):
        resolve_metric_crs(_BERGEN, "EPSG:32632")


@pytest.mark.unit
def test_the_picked_zone_passes_at_and_across_its_edge_on_the_equator() -> None:
    """UTM's scale is 0.9996 on its central meridian and about 1.001 three degrees
    off it at the equator, the worst place for it; a region across a zone edge
    sees a little more at its far corner (1.0015 at 3.5°)."""
    at_edge = box(5.4, -0.3, 6.0, 0.3)  # zone 31, up to 3° east of its 3°E meridian
    across = box(5.5, -0.5, 6.5, 0.5)  # centre on 6°E: zone 32, far corner 3.5° off
    for region in (at_edge, across):
        crs = _auto_utm_crs(region)
        assert resolve_metric_crs(region, crs) == crs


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
    crs = _auto_utm_crs(region)
    assert resolve_metric_crs(region, crs) == crs


@pytest.mark.unit
def test_the_bundled_example_keeps_legacy_ghsci_s_projection() -> None:
    """EPSG:5635 (REGCAN95 / LAEA Europe) is the CRS legacy GHSCI names for Las
    Palmas, and the bundled example reproduces that study in it. It is equal-area, not
    conformal: in Las Palmas it measures 0.985 along a meridian and 1.017 along a
    parallel. It is accepted because EPSG publishes it for the Canary Islands and the
    whole acquisition footprint lies inside that area: a projection made for the
    place is the operator's choice, as legacy GHSCI took it."""
    from ghsci.bundled_data import LAS_PALMAS_REGION_GEOJSON, bundled_data_path
    from ghsci.settings.examples import las_palmas_template

    crs = las_palmas_template().metric_crs
    assert crs is not None
    region = resolve_roi(
        FileSpec(path=str(bundled_data_path(LAS_PALMAS_REGION_GEOJSON)))
    ).geometry
    footprint = buffer_polygon(region, 1600.0, crs=crs.id)

    assert resolve_metric_crs(footprint, crs.id) == crs.id


@pytest.mark.unit
@pytest.mark.parametrize("crs", ["EPSG:4326", "EPSG:2263"])
def test_resolve_metric_crs_rejects_angular_or_non_metre_units(crs: str) -> None:
    with pytest.raises(ValueError, match="metre"):
        resolve_metric_crs(_TURIN, crs)


@pytest.mark.unit
def test_resolve_metric_crs_accepts_projected_metre_units() -> None:
    assert resolve_metric_crs(_TURIN, "EPSG:32632") == "EPSG:32632"


# ---- coerce_to_polygonal -----------------------------------------


@pytest.mark.unit
def test_coerce_passes_through_polygon() -> None:
    poly = box(0.0, 0.0, 1.0, 1.0)
    assert coerce_to_polygonal(poly, context="x").equals(poly)


@pytest.mark.unit
def test_coerce_extracts_polygon_from_mixed_collection() -> None:
    poly = box(0.0, 0.0, 1.0, 1.0)
    line = LineString([(2.0, 2.0), (3.0, 3.0)])
    result = coerce_to_polygonal(GeometryCollection([poly, line]), context="x")
    assert result.equals(poly)


@pytest.mark.unit
def test_coerce_unions_multiple_polygon_parts() -> None:
    a = box(0.0, 0.0, 1.0, 1.0)
    b = box(2.0, 2.0, 3.0, 3.0)
    line = LineString([(5.0, 5.0), (6.0, 6.0)])
    result = coerce_to_polygonal(GeometryCollection([a, b, line]), context="x")
    assert result.geom_type == "MultiPolygon"
    assert result.contains(a.centroid) and result.contains(b.centroid)


@pytest.mark.unit
def test_coerce_without_polygon_raises() -> None:
    gc = GeometryCollection([LineString([(0.0, 0.0), (1.0, 1.0)]), Point(2.0, 2.0)])
    with pytest.raises(ValueError, match="no polygonal area"):
        coerce_to_polygonal(gc, context="ctx-label")


@pytest.mark.unit
def test_coerce_bare_linestring_raises() -> None:
    with pytest.raises(ValueError, match="no polygonal area"):
        coerce_to_polygonal(LineString([(0.0, 0.0), (1.0, 1.0)]), context="x")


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
def test_crsless_file_interpreted_in_source_crs_and_reprojected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gdf = gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(0.0, 0.0, 1000.0, 1000.0)], crs=None
    )
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    poly = read_polygon_from_file("/fake.gpkg", None, None, source_crs="EPSG:3857")
    min_x, min_y, max_x, max_y = poly.bounds
    assert 0.0 <= min_x < 0.02 and 0.0 <= min_y < 0.02
    assert max_x < 0.02 and max_y < 0.02


@pytest.mark.unit
def test_crsless_file_records_source_crs_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gdf = gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(0.0, 0.0, 1000.0, 1000.0)], crs=None
    )
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    roi = resolve_roi(FileSpec(path="/fake.gpkg", source_crs="EPSG:3857"))
    assert roi.provenance["declared_file_crs"] is None
    assert roi.provenance["source_crs"] == "EPSG:3857"
    assert roi.provenance["source_crs_used"] is True
    assert roi.provenance["output_crs"] == "EPSG:4326"


@pytest.mark.unit
def test_file_embedded_crs_wins_over_source_crs_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gdf = gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(0.0, 0.0, 1000.0, 1000.0)], crs="EPSG:3857"
    )
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    poly = read_polygon_from_file("/fake.gpkg", None, None, source_crs="EPSG:4326")
    assert poly.bounds[2] < 0.02


@pytest.mark.unit
def test_file_embedded_crs_records_declared_crs_provenance(tmp_path: Path) -> None:
    path = tmp_path / "embedded_3857.gpkg"
    gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(0.0, 0.0, 1000.0, 1000.0)], crs="EPSG:3857"
    ).to_file(path, driver="GPKG")
    roi = resolve_roi(FileSpec(path=str(path), source_crs="EPSG:4326"))
    assert roi.provenance["declared_file_crs"] == "EPSG:3857"
    assert roi.provenance["source_crs"] is None
    assert roi.provenance["source_crs_used"] is False


@pytest.mark.unit
def test_crsless_file_in_wrong_crs_fails_bounds_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gdf = gpd.GeoDataFrame(
        {"x": [1]}, geometry=[box(400000.0, 5000000.0, 401000.0, 5001000.0)], crs=None
    )
    monkeypatch.setattr(gpd, "read_file", lambda *a, **k: gdf)
    with pytest.raises(ValueError, match="outside valid lon/lat ranges"):
        read_polygon_from_file("/fake.gpkg", None, None)


@pytest.mark.unit
def test_where_filter_no_match_raises(tmp_path: Path) -> None:
    path = tmp_path / "r.gpkg"
    _write_gpkg(path, [box(0.0, 0.0, 1.0, 1.0)], [{"name": "a"}])
    with pytest.raises(ValueError, match="zero rows"):
        read_polygon_from_file(str(path), None, 'name == "z"')


# ---- where-filter safe grammar -----------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    "expr",
    [
        'name == "alpha"',
        "population > 1000",
        'admin_level >= 8 and country == "ES"',
        'code in ["A", "B"] or pop < 5',
        "min_pop <= max_pop",
        "not disabled",
        '(area > 100) & (name != "x")',
    ],
)
def test_validate_where_accepts_column_comparisons(expr: str) -> None:
    validate_where_expression(expr)  # must not raise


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
def test_missing_file_propagates_read_error(tmp_path: Path) -> None:
    with pytest.raises(Exception, match="missing"):
        read_polygon_from_file(str(tmp_path / "missing.gpkg"), None, None)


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
def test_geometry_from_wkt() -> None:
    poly = geometry_from_wkt("POLYGON((0 0,2 0,2 2,0 2,0 0))")
    assert abs(poly.area - 4.0) < 1e-9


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
def test_geometry_from_wkt_malformed_input_fails() -> None:
    with pytest.raises(Exception, match="ParseException|Expected word"):
        geometry_from_wkt("NOT WKT")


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
def test_geometry_from_geojson_bare_geometry() -> None:
    g = {"type": "Polygon", "coordinates": [[[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]]}
    assert abs(geometry_from_geojson(g).area - 4.0) < 1e-9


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


@pytest.mark.unit
def test_geometry_from_geojson_non_polygon_fails() -> None:
    with pytest.raises(ValueError, match="no polygonal area"):
        geometry_from_geojson({"type": "Point", "coordinates": [0, 0]})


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
def test_require_valid_lonlat_bbox_accepts_ordered_bounds() -> None:
    require_valid_lonlat_bbox((-15.5, 28.0, -15.3, 28.2))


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
def test_resolve_file(tmp_path: Path) -> None:
    from shapely.geometry import Polygon

    tri = Polygon([(0.0, 0.0), (2.0, 0.0), (1.0, 2.0)])
    path = tmp_path / "r.gpkg"
    _write_gpkg(path, [tri])
    roi = resolve_roi(FileSpec(path=str(path)))
    assert roi.geometry.equals(tri)
    assert roi.provenance["source_kind"] == "file"


@pytest.mark.unit
def test_resolve_wkt_and_geojson() -> None:
    assert (
        resolve_roi(WKTSpec(wkt="POLYGON((0 0,1 0,1 1,0 1,0 0))")).geometry.area == 1.0
    )
    g = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
    assert resolve_roi(GeoJSONSpec(geojson=g)).geometry.area == 1.0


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


# ---- buffer_polygon -----------------------------------------------


@pytest.mark.unit
def test_buffer_polygon_zero_is_noop() -> None:
    geom = box(-15.5, 28.0, -15.3, 28.2)
    assert buffer_polygon(geom, 0.0) is geom
    assert buffer_polygon(geom, -10.0) is geom


@pytest.mark.unit
def test_buffer_polygon_grows_area_and_stays_4326() -> None:
    # A ~22 km square near Las Palmas (Canary Islands).
    geom = box(-15.5, 28.0, -15.3, 28.2)
    buffered = buffer_polygon(geom, 1600.0)
    # Buffering outward strictly enlarges the footprint and contains the original.
    assert buffered.area > geom.area
    assert buffered.contains(geom)
    # Output is valid EPSG:4326 lon/lat.
    validate_lonlat_bounds(buffered, context="test")
    min_x, min_y, max_x, max_y = buffered.bounds
    assert min_x < -15.5 and max_x > -15.3
    assert min_y < 28.0 and max_y > 28.2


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
def test_buffer_polygon_rejects_non_covering_crs() -> None:
    # Same guard as the network's target_crs: a buffer CRS that doesn't cover the
    # region projects it to infinity. Turin + EPSG:32628 → reject, naming 32632.
    with pytest.raises(ValueError, match="EPSG:32632"):
        buffer_polygon(_TURIN, 1000.0, crs="EPSG:32628")


@pytest.mark.unit
def test_resolve_roi_buffer_m_enlarges_and_records_provenance() -> None:
    base = resolve_roi(BoundsSpec(bbox=(-15.5, 28.0, -15.3, 28.2)))
    buffered = resolve_roi(BoundsSpec(bbox=(-15.5, 28.0, -15.3, 28.2)), buffer_m=1600.0)
    assert buffered.geometry.area > base.geometry.area
    assert buffered.provenance["buffer_m"] == 1600.0
    assert buffered.provenance["buffer_crs"] is None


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
    from ghsci.spatial.geo import _transformer

    to_utm = _transformer(_MOLLWEIDE, "EPSG:32628").transform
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
        geodesic_area_km2(shapely.make_valid(bow_tie))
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


def test_read_vector_features_crsless_uses_source_crs(tmp_path: Path) -> None:
    # Metres in UTM 28N (Dakar area); no CRS stored.
    path = tmp_path / "b.gpkg"
    _write_new_gpkg(path, [box(240000, 1610000, 241000, 1611000)], crs=None)
    result = read_vector_features(
        str(path), layer=None, where=None, source_crs="EPSG:32628"
    )
    assert result.source_crs_used is True
    assert result.source_crs == "EPSG:32628"
    assert result.declared_file_crs is None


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


def test_read_vector_features_bad_bounds(tmp_path: Path) -> None:
    path = tmp_path / "d.gpkg"
    _write_new_gpkg(path, [box(240000, 1610000, 241000, 1611000)], crs=None)
    with pytest.raises(ValueError, match="source_crs"):
        read_vector_features(str(path), layer=None, where=None)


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
    with pytest.raises(SourceCrsBoundsError) as crsless:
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


@pytest.mark.parametrize("where", ["district", "pop"])
def test_read_vector_features_where_that_is_not_a_condition_is_a_where_filter_error(
    tmp_path: Path, where: str
) -> None:
    """A bare column (text or number) is not a true/false condition."""
    path = tmp_path / "bare.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", district=["a"], pop=[10])
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        read_vector_features(str(path), layer=None, where=where)
    assert refused.value.where == where
    assert refused.value.kind == "not_a_condition"
    assert "not a true/false condition" in str(refused.value)


@pytest.mark.parametrize(
    ("where", "refused"),
    [
        ("pop > 0 and pop", True),
        ("pop > 1 and kind", True),
        ("flag and pop > 0", False),
        ("not flag", False),
        ("~(pop > 1)", False),
        ("(pop > 1) | (kind == 'a')", False),
        ("pop", True),
        ("flag", False),
        ("not pop", True),
        ("~pop", True),
        ("(pop > 1) & kind", True),
        ("pop > 1 or True", False),
        ("pop > 1 and 'x'", True),
        ("(pop > 1 and kind) == True", True),
        ("(pop and flag) == True", True),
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
        ("~kind", True),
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


def test_read_vector_features_takes_a_nullable_boolean_column_as_a_condition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file's reader can give a boolean column with gaps pandas' nullable
    ``boolean`` dtype: it is a condition; a gap is not a match."""
    import pandas as pd

    frame = gpd.GeoDataFrame(
        {"flag": pd.array([True, None, False], dtype="boolean"), "pop": [1, 2, 4]},
        geometry=[box(i, 0, i + 1, 1) for i in range(3)],
        crs="EPSG:4326",
    )
    monkeypatch.setattr(gpd, "read_file", lambda *_a, **_k: frame.copy())
    features = read_vector_features(
        str(tmp_path / "x.gpkg"), layer=None, where="flag and pop > 0"
    )
    assert list(features.frame["pop"]) == [1]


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


def test_read_vector_features_where_pandas_cannot_compare_is_a_where_filter_error(
    tmp_path: Path,
) -> None:
    """``pop > (1, 2, 3)`` on a one-row file: pandas raises ``ValueError`` (lengths
    must match); it is refused as a comparison it cannot make."""
    path = tmp_path / "len.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", pop=[1])
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        read_vector_features(str(path), layer=None, where="pop > (1, 2, 3)")
    assert "Lengths must match" in str(refused.value.reason)
    assert refused.value.kind == "mismatch"


@pytest.mark.parametrize("op", [" or ", " | "])
def test_read_vector_features_where_too_long_to_evaluate_is_a_where_filter_error(
    tmp_path: Path, op: str
) -> None:
    """A 2000-term chain nests deeper than ``WHERE_MAX_DEPTH``: too long."""
    path = tmp_path / "long.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", pop=[1])
    where = op.join(["(pop == 1)"] * 2000)
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        read_vector_features(str(path), layer=None, where=where)
    assert refused.value.kind == "too_long"
    assert "(it is too long to evaluate). Write a shorter filter." in str(refused.value)


@pytest.mark.parametrize("where", ["kind is None", "kind is not None"])
def test_where_with_is_is_refused_by_the_grammar(where: str) -> None:
    """pandas never evaluates ``is`` / ``is not``: the grammar refuses them."""
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        validate_where_expression(where)
    assert refused.value.kind == "construct"
    assert refused.value.where == where


@pytest.mark.parametrize("where", ["flag and 3", "code | 1"])
def test_read_vector_features_where_pandas_cannot_evaluate_is_a_where_filter_error(
    tmp_path: Path, where: str
) -> None:
    """The grammar accepts these, but a number column is no operand of and/or."""
    path = tmp_path / "ops.gpkg"
    _write_new_gpkg(path, [box(0, 0, 1, 1)], crs="EPSG:4326", flag=[1], code=[3])
    with pytest.raises(WhereError, match="ROI: where filter") as refused:
        read_vector_features(str(path), layer=None, where=where)
    assert refused.value.kind == "not_a_condition"


@pytest.mark.parametrize(
    "where", ["kind is None", "kind is not None", "flag and 3", "code | 1"]
)
def test_region_preview_with_a_where_pandas_cannot_evaluate_is_a_resolution_error(
    tmp_path: Path, where: str
) -> None:
    from ghsci.api.errors import RegionResolutionError
    from ghsci.api.region_service import RegionPreviewRequest, preview_region

    path = tmp_path / "ops.gpkg"
    _write_gpkg(path, [box(0.0, 0.0, 1.0, 1.0)], [{"kind": "a", "flag": 1, "code": 3}])
    request = RegionPreviewRequest.model_validate(
        {"region": {"kind": "file", "path": str(path), "where": where}}
    )
    with pytest.raises(RegionResolutionError, match="ROI: where filter"):
        preview_region(request, geocoder=None, deployment=None)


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


def test_region_preview_of_a_file_with_no_geometry_is_a_resolution_error(
    tmp_path: Path,
) -> None:
    from ghsci.api.errors import RegionResolutionError
    from ghsci.api.region_service import RegionPreviewRequest, preview_region

    path = tmp_path / "table.gpkg"
    _write_table_gpkg(path)
    request = RegionPreviewRequest.model_validate(
        {"region": {"kind": "file", "path": str(path)}}
    )
    with pytest.raises(RegionResolutionError, match="no geometry"):
        preview_region(request, geocoder=None, deployment=None)


def test_read_vector_features_where_with_missing_values_keeps_the_true_rows(
    tmp_path: Path,
) -> None:
    path = tmp_path / "na.gpkg"
    _write_new_gpkg(
        path,
        [box(0, 0, 1, 1), box(2, 0, 3, 1)],
        crs="EPSG:4326",
        flag=[1, None],
    )
    features = read_vector_features(str(path), layer=None, where="flag == 1")
    assert len(features.frame) == 1


def test_region_preview_with_a_bare_column_where_is_a_resolution_error(
    tmp_path: Path,
) -> None:
    from ghsci.api.errors import RegionResolutionError
    from ghsci.api.region_service import RegionPreviewRequest, preview_region

    path = tmp_path / "bare.gpkg"
    _write_gpkg(path, [box(0.0, 0.0, 1.0, 1.0)], [{"pop": 10}])
    request = RegionPreviewRequest.model_validate(
        {"region": {"kind": "file", "path": str(path), "where": "pop"}}
    )
    with pytest.raises(RegionResolutionError, match="ROI: where filter"):
        preview_region(request, geocoder=None, deployment=None)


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
    assert len(str(refused.value)) < 400
    assert where not in str(refused.value)
