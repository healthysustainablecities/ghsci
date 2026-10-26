"""Tier 2 — what the region preview says about a region's size and projection.

pyproj signs each ring by its winding and adds them, and OGC validity says nothing
about winding, so a region given as WKT or GeoJSON reaches the preview as written.
The preview took ``abs()`` of that signed sum: a valid two-part region whose parts
wind in opposite directions showed almost no area, and a hole wound like its shell
was added instead of removed. The grid-size warning read the same number.
``geodesic_area_km2`` already orients the rings; the preview now measures with it.

The preview also names the region's UTM zone, which the Region page offers as the
map projection to use.
"""

from __future__ import annotations

import math
from typing import Any

import pytest
import shapely.geometry
from hypothesis import assume, given
from hypothesis import strategies as st
from shapely.geometry import MultiPolygon, Polygon, box
from shapely.geometry.polygon import orient

from ghsci.api.region_service import (
    RegionPreviewRequest,
    _candidate_area_sqkm,
    _grid_estimate,
    preview_region,
)
from ghsci.geocoding import GeocodeCandidate
from ghsci.roi._geometry import geodesic_area_km2

pytestmark = pytest.mark.unit


def _preview(geom: Any) -> Any:
    """The unbuffered preview of ``geom`` given as an inline GeoJSON region."""
    request = RegionPreviewRequest.model_validate(
        {
            "region": {
                "kind": "geojson",
                "geojson": shapely.geometry.mapping(geom),
                "buffer_m": 0.0,
            },
            "include_geometry": False,
        }
    )
    return preview_region(request, geocoder=None, deployment=None)


def _reversed(polygon: Polygon) -> Polygon:
    return Polygon(
        list(polygon.exterior.coords)[::-1],
        [list(hole.coords)[::-1] for hole in polygon.interiors],
    )


def _consistently_wound(geom: Any) -> Any:
    if isinstance(geom, MultiPolygon):
        return MultiPolygon([orient(part) for part in geom.geoms])
    return orient(geom)


# Two parts of Gran Canaria's north coast, about 109 km² each.
_WEST = box(-15.60, 28.00, -15.50, 28.10)
_EAST = box(-15.45, 28.00, -15.35, 28.10)


def test_a_region_whose_parts_wind_oppositely_shows_both_parts() -> None:
    region = MultiPolygon([_WEST, _reversed(_EAST)])
    assert region.is_valid

    summary = _preview(region)

    both = geodesic_area_km2(_WEST) + geodesic_area_km2(_EAST)
    assert summary.area_sqkm == pytest.approx(both)
    assert summary.boundary_area_sqkm == pytest.approx(both)
    same_winding = MultiPolygon([_WEST, _EAST])
    assert summary.estimated_grid_cells == _grid_estimate(same_winding, None)[0]


def test_a_hole_wound_like_its_shell_is_removed() -> None:
    shell = box(-15.60, 28.00, -15.50, 28.10)
    hole = box(-15.58, 28.02, -15.53, 28.07)
    region = Polygon(shell.exterior.coords, [hole.exterior.coords])
    assert region.is_valid
    assert region.exterior.is_ccw == region.interiors[0].is_ccw

    summary = _preview(region)

    expected = geodesic_area_km2(shell) - geodesic_area_km2(hole)
    assert summary.area_sqkm == pytest.approx(expected)
    assert summary.estimated_grid_cells == _grid_estimate(orient(region), None)[0]


def test_the_preview_names_the_zone_an_empty_projection_uses() -> None:
    from ghsci.roi._geometry import resolve_metric_crs

    summary = _preview(_WEST)

    assert summary.utm_crs == "EPSG:32628"
    assert summary.utm_crs == resolve_metric_crs(_WEST, None)


def test_a_search_candidate_shows_both_parts_whatever_their_winding() -> None:
    candidate = GeocodeCandidate(
        display_name="Two parts",
        geojson_geometry=shapely.geometry.mapping(
            MultiPolygon([_WEST, _reversed(_EAST)])
        ),
    )
    assert _candidate_area_sqkm(candidate) == pytest.approx(
        geodesic_area_km2(_WEST) + geodesic_area_km2(_EAST)
    )


# ---- any valid region, any winding --------------------------------------


@st.composite
def _ring(draw: st.DrawFn, cx: float, cy: float, radius: float) -> list[Any]:
    """A simple ring star-shaped about (cx, cy): every vertex within ``radius`` and
    every edge at least ``0.35 * radius`` from the centre."""
    n = draw(st.integers(5, 12))
    step = 2.0 * math.pi / n
    vertices = []
    for i in range(n):
        angle = i * step + draw(st.floats(-step / 4.0, step / 4.0))
        rho = radius * draw(st.floats(0.6, 1.0))
        vertices.append((cx + rho * math.cos(angle), cy + rho * math.sin(angle)))
    return vertices


@st.composite
def _part(draw: st.DrawFn, cx: float, cy: float, radius: float) -> Polygon:
    """A polygon about (cx, cy), with or without a hole, each ring wound at random."""
    shell = draw(_ring(cx, cy, radius))
    holes = []
    if draw(st.booleans()):
        m = draw(st.integers(3, 8))
        turn = draw(st.floats(0.0, 2.0 * math.pi))
        hole_radius = 0.3 * radius
        holes.append(
            [
                (
                    cx + hole_radius * math.cos(turn + 2.0 * math.pi * j / m),
                    cy + hole_radius * math.sin(turn + 2.0 * math.pi * j / m),
                )
                for j in range(m)
            ]
        )
    if draw(st.booleans()):
        shell = shell[::-1]
    holes = [hole[::-1] if draw(st.booleans()) else hole for hole in holes]
    return Polygon(shell, holes)


@st.composite
def _regions(draw: st.DrawFn) -> Any:
    """A valid Polygon or MultiPolygon of one to three disjoint parts."""
    cx = draw(st.floats(-170.0, 160.0))
    cy = draw(st.floats(-60.0, 60.0))
    radius = draw(st.floats(0.005, 0.3))
    count = draw(st.integers(1, 3))
    parts = [draw(_part(cx + 2.5 * radius * i, cy, radius)) for i in range(count)]
    if count == 1 and draw(st.booleans()):
        return parts[0]
    return MultiPolygon(parts)


@given(region=_regions())
def test_the_preview_area_is_the_geodesic_area_of_any_valid_region(
    region: Any,
) -> None:
    assume(region.is_valid)

    summary = _preview(region)

    assert summary.area_sqkm == pytest.approx(geodesic_area_km2(region), rel=1e-9)
    assert summary.boundary_area_sqkm == pytest.approx(
        geodesic_area_km2(region), rel=1e-9
    )
    assert (
        summary.estimated_grid_cells
        == _grid_estimate(_consistently_wound(region), None)[0]
    )
