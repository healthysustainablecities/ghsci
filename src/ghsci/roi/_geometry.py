"""Pure-geometry helpers for resolving a Region of Interest to a polygon.

Everything here outputs an EPSG:4326 shapely (Multi)Polygon, coerced to its
polygonal area. No ghsci coupling — depends only on shapely / geopandas /
pyproj.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from typing import TYPE_CHECKING, Any

import shapely
import shapely.errors
import shapely.geometry
import shapely.ops
import shapely.prepared
import shapely.wkt
from shapely.geometry.base import BaseMultipartGeometry
from shapely.geometry.polygon import orient

from ghsci.roi import ROIError
from ghsci.roi._where import WhereError, compile_where, parse_where

if TYPE_CHECKING:
    import geopandas

# Default acquisition buffer (metres): the legacy GHSCI v0 ``study_buffer``.
# Single source of truth for the ``region.buffer_m`` / RegionLoaderParams default
# so the value lives in exactly one place. Buffering is an roi concern, and this
# module is a leaf both ``settings`` and ``loaders`` import — no import cycle.
LEGACY_STUDY_BUFFER_M: float = 1600.0

# Segments per quarter circle of a buffer's rounded corners: shapely's default, which
# every buffer here has always used. PostGIS's ``ST_Buffer`` draws 8, so legacy GHSCI's
# buffered study region (and the network cut from it) differs from ours at its edge;
# ``legacy_v4_16`` asks for 8 (``buffer_polygon(..., quad_segs=8)``).
DEFAULT_BUFFER_QUAD_SEGS: int = 16


@lru_cache(maxsize=1)
def _geod() -> Any:
    """The shared WGS84 ``Geod`` (created once; pyproj imported lazily to match
    this module's no-top-level-pyproj style)."""
    from pyproj import Geod

    return Geod(ellps="WGS84")


def geodesic_area_km2(geom: Any) -> float:
    """Geodesic area of an EPSG:4326 shapely geometry, in km², measured AS GIVEN.

    Single source of truth for the ``abs(Geod.geometry_area_perimeter(g)[0]) /
    1e6`` computation reused by ``population_per_sqkm``, the region covariates,
    and ``RasterGridLoader``.

    Measures the polygon whose vertices it is handed — it does not know, and cannot
    recover, whether those vertices are a faithful sample of a curved edge. Callers
    projecting a cell out of a projected CRS must pass it through
    ``to_4326_densified`` first (see ``densify_segment_length_m``)."""
    return (
        abs(float(_geod().geometry_area_perimeter(_consistently_wound(geom))[0]))
        / 1_000_000.0
    )


def planar_area_km2(geom: Any, crs: str | None = None) -> tuple[float, str]:
    """``(area in km², the CRS it was measured in)`` of an EPSG:4326 geometry, projected
    into the metric CRS ``crs`` (an auto-picked UTM zone when ``None``): the planar
    ``ST_Area(geom) / 10^6`` legacy GHSCI takes of its study region in the project CRS.
    Measures the polygon whose vertices it is handed, as :func:`geodesic_area_km2`."""
    from ghsci.spatial.geo import reproject

    metric_crs = resolve_metric_crs(geom, crs)
    projected = reproject(geom, src_crs="EPSG:4326", dst_crs=metric_crs)
    return projected.area / 1e6, metric_crs


def _consistently_wound(geom: Any) -> Any:
    """``geom`` with every exterior ring counter-clockwise and every hole clockwise.

    pyproj signs each ring by its winding and ADDS them, so a hole wound like its
    shell adds its area instead of removing it, and parts of opposite winding cancel
    each other (a valid region measured 544 km² instead of 327, and a valid
    multipart one measured 0). OGC validity does not fix winding, and WKT or
    single-geometry GeoJSON regions reach here as given. A lone ring needs nothing:
    ``abs()`` settles its winding."""
    if isinstance(geom, shapely.geometry.Polygon):
        return orient(geom) if geom.interiors else geom
    if isinstance(geom, shapely.geometry.MultiPolygon):
        return shapely.geometry.MultiPolygon([orient(part) for part in geom.geoms])
    return geom


def _polygon_parts(geom: Any) -> list[Any]:
    """The ``Polygon`` members of ``geom``, recursing into multipart geometries.

    Lines and points yield nothing: they are not area."""
    if isinstance(geom, shapely.geometry.Polygon):
        return [] if geom.is_empty else [geom]
    if isinstance(geom, BaseMultipartGeometry):
        parts: list[Any] = []
        for part in geom.geoms:
            parts.extend(_polygon_parts(part))
        return parts
    return []


def geodesic_polygonal_area_km2(geom: Any) -> float:
    """Geodesic area (km²) of the *polygonal* parts of an EPSG:4326 geometry.

    Lines and points contribute nothing: a cell grazing the analysis-region boundary
    intersects it in a line, which is zero overlap, not a sliver of it. An
    ``intersection`` can also return a ``GeometryCollection`` mixing polygons with
    dangling edges, so the polygonal parts are extracted rather than assumed.

    Summed with ``abs()`` **per part**, over consistently wound rings (see
    ``_consistently_wound``): a signed sum across parts of mixed ring orientation
    would cancel them against each other instead of adding."""
    return sum(geodesic_area_km2(part) for part in _polygon_parts(geom))


# ---- Projected-CRS cells: curved edges in EPSG:4326 -------------------

DENSIFY_AREA_RTOL: float = 1e-7
"""Relative geodesic-area convergence target for ``densify_segment_length_m``.

On a 100 m cell (10⁴ m²) this pins the area to roughly **1e-3 m²** — far below any
population-relevant effect, while still converging in one or two refinements."""

_DENSIFY_MAX_PASSES = 8


@lru_cache(maxsize=32)
def _is_epsg_4326(crs_id: str) -> bool:
    import pyproj

    return pyproj.CRS.from_user_input(crs_id).to_epsg() == 4326


def _to_4326_transform(crs_id: str) -> Any:
    """Transform callable from ``crs_id`` to EPSG:4326, via the shared
    per-pair Transformer cache in ``spatial.geo`` (PROJ pipeline construction
    is expensive; the per-cell paths hit the same handful of CRS pairs
    hundreds of thousands of times)."""
    from ghsci.spatial.geo import transformer

    return transformer(crs_id, "EPSG:4326").transform


def _ring_edges(geom: Any) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Every consecutive vertex pair of every ring of ``geom``'s polygonal parts."""
    edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for poly in _polygon_parts(geom):
        for ring in (poly.exterior, *poly.interiors):
            coords = list(ring.coords)
            edges.extend(zip(coords[:-1], coords[1:], strict=True))
    return edges


def _longest_edge(geom: Any) -> float:
    return max(
        (math.hypot(x1 - x0, y1 - y0) for (x0, y0), (x1, y1) in _ring_edges(geom)),
        default=0.0,
    )


def densify_segment_length_m(
    sample_geoms: Iterable[Any],
    *,
    source_crs: str,
    area_rtol: float = DENSIFY_AREA_RTOL,
) -> float | None:
    """The edge-segment length (in ``source_crs`` units) a grid's cells must be
    subdivided to before transforming, or ``None`` when their corners already suffice.

    A rectangle in a **projected** CRS (Mollweide for GHS-POP, UTM for the metric
    fishnet) does not have straight edges in EPSG:4326 — it has curved ones.
    Transforming only its four corners therefore measures a slightly *different*
    polygon than the cell actually is, so a geodesic area taken from those corners is
    an approximation, not an exact area. Subdividing the edges in the source CRS,
    where they genuinely are straight, bounds that error.

    Rather than assert a segment length, this *measures* one: for each sample it halves
    the subdivision until the transformed cell's geodesic area stops moving by more than
    ``area_rtol``, and takes the **finest** requirement across the samples.

    **Several samples, because one proves nothing.** Inverse-projection curvature varies
    with position, so a cell at the centre of a UTM zone and a cell at its edge do not
    need the same subdivision. Callers pass representative geometry — the extremes of
    the grid and its middle — and the strictest answer wins.

    This is an **empirical convergence check over the sampled geometry**, not a proof of
    a global bound: it establishes what the sampled positions require, and nothing
    stronger. In the common case — a 100 m cell under any sane projection, and every
    geographic source, where the corners are already converged — every sample returns
    "no subdivision needed" and the per-cell path costs nothing."""
    if _is_epsg_4326(source_crs):
        return None  # already lon/lat: its edges ARE the authored ones.
    transform = _to_4326_transform(source_crs)
    required = [
        _densify_segment_length_for(geom, transform, source_crs, area_rtol)
        for geom in sample_geoms
    ]
    finest = [length for length in required if length is not None]
    return min(finest) if finest else None


def _densify_segment_length_for(
    sample_geom: Any, transform: Any, source_crs: str, area_rtol: float
) -> float | None:
    """The subdivision one sample cell needs, by halving until its geodesic area
    converges. ``None`` when its corners already converge."""
    from ghsci.spatial.geo import transform_coords

    def geodesic_area(segment_m: float | None) -> float:
        source = (
            sample_geom
            if segment_m is None
            else shapely.segmentize(sample_geom, max_segment_length=segment_m)
        )
        return geodesic_polygonal_area_km2(transform_coords(source, transform))

    coarser_length: float | None = None
    coarser_area = geodesic_area(None)
    segment_m = _longest_edge(sample_geom)
    for _ in range(_DENSIFY_MAX_PASSES):
        segment_m /= 2.0
        finer_area = geodesic_area(segment_m)
        if (
            coarser_area > 0.0
            and abs(finer_area - coarser_area) <= area_rtol * coarser_area
        ):
            return coarser_length
        coarser_length, coarser_area = segment_m, finer_area
    raise ValueError(
        f"densify_segment_length_m: the geodesic area of a {source_crs} cell did not "
        f"converge to a relative tolerance of {area_rtol} within "
        f"{_DENSIFY_MAX_PASSES} refinements. The cell is too large, or the CRS is "
        "too distorted here, for a polygonal approximation of its EPSG:4326 footprint."
    )


def to_4326_densified(
    geom: Any, *, source_crs: str, max_segment_m: float | None
) -> Any:
    """Transform ``geom`` into EPSG:4326, subdividing its edges first when
    ``max_segment_m`` is set (see ``densify_segment_length_m``).

    The result is the cell's **footprint of record**: it is what gets stored as
    ``geometry_wkb_hex``, what ``area_km2`` measures, and what the analysis-region
    overlap fraction intersects. Stored polygon, stored area and stored fraction
    therefore all describe the same shape — a cell is never a four-corner box
    carrying an area that belongs to some other polygon."""
    if _is_epsg_4326(source_crs):
        return geom
    source = (
        geom
        if max_segment_m is None
        else shapely.segmentize(geom, max_segment_length=max_segment_m)
    )
    from ghsci.spatial.geo import transform_coords

    return transform_coords(source, _to_4326_transform(source_crs))


def to_4326_densified_many(
    geoms: Sequence[Any], *, source_crs: str, max_segment_m: float | None
) -> list[Any]:
    """``to_4326_densified`` over many geometries, aligned with the input.

    The scalar form stays: one geometry has nothing to batch, and it is the
    definition this must agree with. Grid paths call this instead, because they
    run the same two operations once per cell over hundreds of thousands of
    cells."""
    if _is_epsg_4326(source_crs):
        return list(geoms)
    return transform_densified(
        geoms, transform=_to_4326_transform(source_crs), max_segment_m=max_segment_m
    )


def transform_densified(
    geoms: Sequence[Any], *, transform: Any, max_segment_m: float | None
) -> list[Any]:
    """Densify and reproject many geometries with **one** call to ``transform``.

    ``transform`` is a pyproj-style ``(xs, ys) -> (xs, ys)`` callable, which is
    already array-native; ``transform_coords`` hands it one geometry's
    coordinates at a time, so a per-cell loop pays a Python call and a PROJ call
    per cell. Pulling every vertex out at once, projecting the two coordinate
    arrays and writing them back does the identical arithmetic on the identical
    values — vertex for vertex, in the same order — and the shapes come back with
    their structure untouched, because only the coordinates are replaced.

    Bit-identity with the per-geometry form is not incidental here: a cell's
    EPSG:4326 footprint is what gets stored as ``geometry_wkb_hex`` and what
    ``area_km2`` measures, so a batched path that merely *approximated* the scalar
    one would silently restate every stored geometry. ``test_batched_densified_
    reprojection_matches_the_scalar_helper`` pins it.
    """
    import numpy as np

    # ``np.array``, not ``asarray``: ``set_coordinates`` replaces the slots of the
    # array it is given, so an ndarray passed in by a caller would come back
    # reprojected. Shapely geometries are themselves immutable, so the geometries
    # a caller holds are never at risk — only the container.
    array = np.array(geoms, dtype=object)
    if array.size == 0:
        return []
    dense = (
        array
        if max_segment_m is None
        else shapely.segmentize(array, max_segment_length=max_segment_m)
    )
    coords = shapely.get_coordinates(dense)
    xs, ys = transform(coords[:, 0], coords[:, 1])
    shapely.set_coordinates(dense, np.column_stack([xs, ys]))
    return list(dense)


# ---- Analysis-region overlap -----------------------------------------

_UNIT_EPS = 1e-3
"""How far outside [0, 1] a computed fraction may land before it is an error.

Not float noise alone. Areas are geodesic, so a cell edge is the geodesic between
its vertices; ``cell ∩ region`` adds vertices where the region's boundary meets that
edge, and the geodesics through them cut the curve differently. Where the boundary
runs just inside the cell's equatorward edge the overlap measures *larger* than the
cell, by at most about ``side · tan|latitude| / (12 · Earth radius)``: 8.9e-7 for a
100 m cell at 34° (Rome, Georgia hit 2.4e-7), 3.6e-5 for a 1 km cell at 70°, 1.8e-4
for a 5 km one. A cell in the wrong CRS is off by orders of magnitude, not by that."""


class AnalysisRegionOverlap:
    """The geodesic fraction of a grid cell's AREA that lies inside the analysis region.

        analysis_region_area_fraction
            = geodesic_area(cell ∩ project_region) / geodesic_area(cell)

    The geometric boundary quantity: it decides which cells belong to the region
    (any positive fraction), and at the pixel level it apportions population. A cell
    straddling the boundary contributes the share of its *population* inside the
    region (``analysis_region_overlap_fraction``), measured on the source's own
    pixels; only where a cell is one source pixel, or holds no population, is that
    share this area fraction.

    The region is normalized and prepared **once**, at construction — ``make_valid``,
    polygonal extraction and the prepared spatial index are per-region work, not
    per-cell work. Constructing one of these per cell (the shape a bare
    ``f(cell, region)`` helper would force) would re-prepare a city polygon hundreds
    of thousands of times.

    The cell handed to ``fraction`` must be the same densified EPSG:4326 footprint
    that gets stored (see ``to_4326_densified``), so the persisted fraction and the
    persisted geometry describe one shape."""

    def __init__(self, region_4326: Any) -> None:
        region = region_4326
        if not region.is_valid:
            region = shapely.make_valid(region)
        self._region = coerce_to_polygonal(region, context="analysis region")
        self._prepared = shapely.prepared.prep(self._region)

    @property
    def region(self) -> Any:
        """The normalized (valid, polygonal) region the fractions are measured against."""
        return self._region

    def fraction(self, cell_4326: Any) -> float:
        cell, cell_area = self._validate_and_area(cell_4326)
        return self._fraction_given_area(cell, cell_area)

    def fraction_given_area(self, cell_4326: Any, cell_area_km2: float) -> float:
        """``fraction`` for a caller that already knows the cell's geodesic
        area — the vectorized raster path row-caches it (one ``Geod`` call per
        raster row; exact, because a north-up geographic lattice's cell shape
        is longitude-translation invariant). The cell must be valid with
        positive area; pixel boxes are by construction."""
        return self._fraction_given_area(cell_4326, cell_area_km2)

    def evaluate(self, cells_4326: Iterable[Any]) -> tuple[list[float], list[float]]:
        """Batched ``(fractions, areas_km2)`` for many cells in **one** geodesic pass.

        Returns two lists aligned with ``cells_4326``: each cell's overlap fraction
        (identical, cell-for-cell, to ``fraction``) and the geodesic ``area_km2`` of
        the stored footprint. The point is to compute each cell's geodesic area
        **once** and hand it back for the ``area_km2`` stamp, instead of the scalar
        loader computing it twice (here as the fraction denominator, and again in
        ``emit_cell``). For a valid single-polygon cell — every cell the pixel path
        produces — the returned area equals ``geodesic_area_km2(cell)`` exactly.

        There is no batched geodesic-area API (pyproj ``Geod`` is one geometry per
        call), so this still loops in Python; the win is halving the per-cell geodesic
        work and giving the vectorised loader a single call site."""
        fractions: list[float] = []
        areas: list[float] = []
        for cell_4326 in cells_4326:
            cell, cell_area = self._validate_and_area(cell_4326)
            fractions.append(self._fraction_given_area(cell, cell_area))
            areas.append(cell_area)
        return fractions, areas

    @staticmethod
    def _validate_and_area(cell_4326: Any) -> tuple[Any, float]:
        cell = cell_4326
        if not cell.is_valid:
            cell = shapely.make_valid(cell)
        cell_area = geodesic_polygonal_area_km2(cell)
        if cell_area <= 0.0:
            raise ValueError(
                "AnalysisRegionOverlap: grid cell has zero geodesic area, so its "
                "overlap fraction is undefined. A degenerate cell is a bug in grid "
                "construction, not something to score as 0."
            )
        return cell, cell_area

    def _fraction_given_area(self, cell: Any, cell_area: float) -> float:
        # Topology first: `covers` (not `contains` — a cell sharing an edge with the
        # region is fully covered but not "contained") and `intersects` settle the
        # overwhelming majority of cells without any geodesic work at all. Only true
        # boundary cells pay for an intersection.
        if self._prepared.covers(cell):
            return 1.0
        if not self._prepared.intersects(cell):
            return 0.0
        overlap = geodesic_polygonal_area_km2(cell.intersection(self._region))
        return _as_unit_fraction(overlap / cell_area)


def _as_unit_fraction(value: float) -> float:
    """Clamp float noise around [0, 1]; raise on anything materially outside it.

    A fraction of 1.0 + 2e-7 is geodesic geometry (see ``_UNIT_EPS``); a fraction of
    1.4 is a bug (a mis-CRS'd cell, a region that isn't the region), and silently
    clamping it would bury exactly the kind of error this whole change exists to stop
    hiding."""
    if -_UNIT_EPS <= value < 0.0:
        return 0.0
    if 1.0 < value <= 1.0 + _UNIT_EPS:
        return 1.0
    if 0.0 <= value <= 1.0:
        return value
    raise ValueError(
        f"AnalysisRegionOverlap: computed an overlap fraction of {value!r}, which is "
        "materially outside [0, 1]. The cell and the analysis region are probably not "
        "in the same CRS."
    )


@dataclass(frozen=True)
class FilePolygonResult:
    geometry: Any
    declared_file_crs: str | None
    source_crs: str | None
    source_crs_used: bool
    output_crs: str = "EPSG:4326"


def polygonal_parts(geom: Any) -> list[Any]:
    """The parts of ``geom`` that ``coerce_to_polygonal`` keeps: ``geom`` itself when
    a (Multi)Polygon, the (Multi)Polygons directly inside a multipart geometry, and
    none of a line or point."""
    if isinstance(geom, shapely.geometry.Polygon | shapely.geometry.MultiPolygon):
        return [geom]
    if isinstance(geom, BaseMultipartGeometry):
        return [
            part
            for part in geom.geoms
            if isinstance(
                part, shapely.geometry.Polygon | shapely.geometry.MultiPolygon
            )
        ]
    return []  # LineString, Point, LinearRing, …


def coerce_to_polygonal(geom: Any, *, context: str) -> Any:
    """Reduce ``geom`` to its polygonal area, dropping non-areal parts.

    ``shapely``'s ``intersection`` / ``union_all`` can return a
    ``GeometryCollection`` mixing polygons with dangling lines/points (e.g.
    two polygons touching only along an edge). Only the polygonal part is a
    valid ROI; the slivers are dropped.

    Raises ``ValueError`` when nothing polygonal with positive area survives —
    an all-line/point result is a mis-configured source, not a region.
    (``is_empty`` alone misses this: a line-only collection is non-empty but
    has zero area.)
    """
    polygonal: Any
    parts = polygonal_parts(geom)
    if len(parts) == 1 and parts[0] is geom:  # a (Multi)Polygon is its own part
        polygonal = geom
    elif parts:
        polygonal = shapely.ops.unary_union(parts)
    else:
        polygonal = shapely.geometry.Polygon()
    if polygonal.is_empty or polygonal.area == 0.0:
        raise ValueError(
            f"ROI: {context} produced no polygonal area (the result was empty "
            "or contained only lines/points). This usually means a "
            "mis-configured source, layer, or `where` filter — or two polygons "
            "that only touch at their boundary."
        )
    return polygonal


def reproject_to_4326(geom: Any, src_crs: str) -> Any:
    """Reproject ``geom`` from ``src_crs`` to EPSG:4326 (no-op if already 4326).

    Vertices only: an edge that is long in ``src_crs`` becomes a chord. A region's
    edges are then cut short, once, by :func:`densify_region`. A *grid cell* out of a
    projected CRS must go through ``to_4326_densified`` instead — see the note on
    ``geodesic_area_km2``."""
    if _is_epsg_4326(src_crs):
        return geom
    from ghsci.spatial.geo import transform_coords

    return transform_coords(geom, _to_4326_transform(src_crs))


REGION_MAX_SEGMENT_DEG: float = 0.01
"""The longest edge a region keeps, in degrees: about 1.1 km north to south."""


def densify_region(geom: Any) -> Any:
    """``geom`` (EPSG:4326) with no edge longer than ``REGION_MAX_SEGMENT_DEG``.

    An edge is straight in one CRS only. Reprojected by its two ends, the side of a
    0.7° box at London runs 58 m from the parallel it stands for, so each step that
    works in another CRS would cut the data along another line. A boundary whose edges
    are all short comes back as it is: ``segmentize`` would drop its repeated vertices.

    A user's own areas are cut by this rule too, so that they meet the region's line."""
    # A piece of 0.01° can come out a rounding longer: it must not be cut again.
    longest = REGION_MAX_SEGMENT_DEG * (1 + 1e-9)
    if _longest_edge(geom) <= longest:
        return geom
    return shapely.segmentize(geom, max_segment_length=longest)


def ground_area_km2(geom: Any) -> float:
    """Geodesic area of an EPSG:4326 shape whose edges are straight in degrees, as
    :func:`densify_region` leaves a region's, in km².

    For shares and differences of shapes with the same side but not the same vertices
    on it: ``geodesic_area_km2`` takes a long side as a great circle, so a strip a
    rounding wide would have the area between the two lines."""
    return geodesic_area_km2(densify_region(geom))


def validate_lonlat_bounds(geom: Any, *, context: str) -> None:
    """Raise unless a final EPSG:4326 geometry has valid lon/lat bounds."""
    min_x, min_y, max_x, max_y = geom.bounds
    if not (-180.0 <= min_x and max_x <= 180.0 and -90.0 <= min_y and max_y <= 90.0):
        raise ValueError(
            f"ROI: {context} has EPSG:4326 bounds "
            f"({min_x:.1f}, {min_y:.1f}, {max_x:.1f}, {max_y:.1f}) outside valid "
            "lon/lat ranges. Check the source CRS and geometry coordinates."
        )


ANTIMERIDIAN_MARGIN_DEG: float = 0.5
"""How close to ±180° of longitude a region may come: room for its buffer and for what
the steps read around it."""


def refuse_antimeridian(geom: Any) -> None:
    """Raise :class:`ROIError` for a region (EPSG:4326) at the 180° meridian.

    Its bounds and centroid mean nothing once its parts lie on both sides, and its
    buffer leaves the longitudes; the projection it was then told to use was wrong too.
    Bounds wider than half the globe are taken for a region in two such parts."""
    min_x, _, max_x, _ = geom.bounds
    limit = 180.0 - ANTIMERIDIAN_MARGIN_DEG
    if max_x - min_x > 180.0 or min_x <= -limit or max_x >= limit:
        raise ROIError(
            "The study area reaches the 180° meridian. GHSCI cannot compute a study "
            "area there."
        )


def _auto_utm_crs(geom: Any) -> str:
    """UTM CRS for ``geom``'s centroid (EPSG:326## north / 327## south).

    Deliberate hand-roll: ``pyproj.aoi.query_utm_crs_info`` /
    ``GeoSeries.estimate_utm_crs`` answer the same question, but this stays —
    deterministic, no GeoSeries construction, and the zone-61 clamp below is
    documented. Reach for the pyproj forms in NEW code that already holds a
    GeoSeries; do not re-invent a third resolver."""
    centroid = geom.centroid
    lon = max(-180.0, min(180.0, float(centroid.x)))
    # Clamp to 1..60: a centroid at exactly +180° would otherwise yield zone 61
    # (EPSG:32661 / 32761, which don't exist) and crash pyproj.
    zone = min(60, int((lon + 180.0) / 6.0) + 1)
    base = 32600 if centroid.y >= 0 else 32700
    return f"EPSG:{base + zone}"


METRIC_CRS_MAX_SCALE_ERROR: float = 0.005
"""The most a metric CRS may get a distance wrong on the study area, in any
direction: 0.5 %. UTM keeps within 0.04 % on its central meridian and about 0.1 % at
the edge of its zone at the equator, its worst place; Web Mercator measures London
1.61 and Bergen 2.02 times too long."""

METRIC_CRS_ACCEPTED_MAX_ERROR: float = 0.04
"""The same with the operator's explicit exception: 4 %, which holds legacy GHSCI's
equal-area CRS for Las Palmas (EPSG:5635, 3.6 %)."""


METRIC_CRS_REACH_M: float = 2000.0
"""How far past the buffered region a metric CRS is measured: it covers the margins the
steps add (the 500 m network guard, a 1 km heat cell, the 1.6 km vegetation search)."""


class MetricCrsError(ValueError):
    """A configured metric CRS that cannot measure the region in true metres.

    ``error_code`` is the subtype the run-failure screen routes to Settings › Study area ›
    Map projection on; ``suggested_crs`` is the region's UTM zone, which the message
    offers instead and which an empty ``metric_crs`` picks; ``None`` when that zone would
    be refused too."""

    error_code = "metric_crs_invalid"

    def __init__(
        self,
        message: str,
        *,
        suggested_crs: str | None,
        error: float | None = None,
        limit: float | None = None,
    ) -> None:
        super().__init__(message)
        self.suggested_crs = suggested_crs
        self.error = error
        self.limit = limit


def _region_points(geom: Any) -> list[tuple[float, float]]:
    """The four corners of ``geom``'s bounding box and its centroid, as (lon, lat).

    A sample, not a bound: where the scale turns inside the box, as between the two
    standard parallels of a conic, the error at these five points can read low.
    Against 200 m steps over the whole box, measured on 2026-12-31: 0.934 % for 0.972 %
    (Lambert conic, parallels 38° and 54°, a box 10° tall), 1.403 % for 1.507 %
    (Mollweide, Madrid)."""
    min_x, min_y, max_x, max_y = (float(v) for v in geom.bounds)
    centroid = geom.centroid
    return [
        (min_x, min_y),
        (min_x, max_y),
        (max_x, min_y),
        (max_x, max_y),
        (float(centroid.x), float(centroid.y)),
    ]


def distance_error(crs_id: str, domain: Any) -> float:
    """The largest relative error of a distance measured in ``crs_id`` over
    ``domain`` (EPSG:4326), in any direction; ``math.inf`` where it has no finite
    answer. The larger of two measurements at the domain's corners and centroid, so
    it can read a little low (:func:`_region_points`):

    * Tissot's indicatrix, ``max(|a - 1|, |b - 1|)``: the exact worst direction at a
      point (Snyder 1987).
    * The distances between those points, projected against geodesic: catches what
      point factors cannot, a seam or formulas that ignore the ellipsoid.
    """
    import numpy as np
    import pyproj

    from ghsci.spatial.geo import transformer

    points = _region_points(domain)
    lons = np.array([lon for lon, _ in points])
    lats = np.array([lat for _, lat in points])
    try:
        crs = pyproj.CRS.from_user_input(crs_id)
        # get_factors counts longitude from the CRS's own prime meridian (Ferro,
        # Lisbon, Rome), the transformer below from Greenwich.
        meridian = crs.prime_meridian
        assert meridian is not None  # every projected CRS names one
        offset = math.degrees(
            float(meridian.longitude) * float(meridian.unit_conversion_factor)
        )
        factors = pyproj.Proj(crs).get_factors(lons - offset, lats)
        x, y = transformer("EPSG:4326", crs_id).transform(lons, lats)
    except pyproj.exceptions.ProjError:
        return math.inf
    errors = [
        abs(float(scale) - 1.0)
        for axis in (factors.tissot_semimajor, factors.tissot_semiminor)
        for scale in np.atleast_1d(axis)
    ]
    projected = list(zip(x.tolist(), y.tolist(), strict=True))
    for i, j in combinations(range(len(points)), 2):
        ground = _geod().inv(*points[i], *points[j])[2]
        if ground >= 1.0:
            errors.append(abs(math.dist(projected[i], projected[j]) / ground - 1.0))
    return max(errors) if all(map(math.isfinite, errors)) else math.inf


def measurement_domain(region: Any, reach_m: float) -> Any:
    """The EPSG:4326 box a metric CRS is measured on: the bounds of ``region``
    buffered by ``reach_m`` metres in the region's auto UTM zone."""
    return shapely.box(*buffer_polygon(region, reach_m).bounds)


def check_metric_crs(
    crs_id: str,
    domain: Any,
    *,
    accept_distortion: bool = False,
    setting: str = "metric_crs",
    auto_picked: bool = False,
) -> float:
    """``crs_id``'s :func:`distance_error` over ``domain``, or raise
    :class:`MetricCrsError` (``ValueError`` for a code that is refused) when it is
    above ``METRIC_CRS_MAX_SCALE_ERROR``, or with ``accept_distortion`` above
    ``METRIC_CRS_ACCEPTED_MAX_ERROR``.

    ``setting`` is the setting that holds ``crs_id``, which the message names. Another
    than ``metric_crs`` raises a plain ``ValueError``: the error's code opens Map
    projection. ``auto_picked``: no setting holds it, so there is none to remove."""
    import pyproj

    crs_id = validate_metric_crs(crs_id, setting=setting)
    error = distance_error(crs_id, domain)
    limit = (
        METRIC_CRS_ACCEPTED_MAX_ERROR
        if accept_distortion
        else METRIC_CRS_MAX_SCALE_ERROR
    )
    if error <= limit:
        return error
    utm = _auto_utm_crs(domain)
    uncovered = error > 1.0  # includes infinity
    problem = (
        "does not cover this region"
        if uncovered
        else "does not measure this region true to scale: distances are up to "
        f"{error:.1%} off (limit {limit:.1%})"
    )
    zone_fits = distance_error(utm, domain) <= METRIC_CRS_MAX_SCALE_ERROR
    if not zone_fits:
        advice = (
            "The region is too wide for a single UTM zone at this accuracy: set "
            f"{setting} to a projection made for the area."
        )
    elif auto_picked:
        advice = f"Set {setting} to the local UTM zone {utm}."
    else:
        advice = (
            f"Use the local UTM zone {utm}, or remove {setting} to pick the zone "
            "automatically."
        )
    message = (
        f"{setting} {crs_id} ({pyproj.CRS.from_user_input(crs_id).name}) "
        f"{problem}. {advice}"
    )
    if setting != "metric_crs":
        raise ValueError(message)
    raise MetricCrsError(
        message,
        suggested_crs=utm if zone_fits else None,
        error=None if uncovered else error,
        limit=None if uncovered else limit,
    )


def region_metric_crs(
    region: Any, configured: str | None, *, buffer_m: float, accept_distortion: bool
) -> tuple[str, float]:
    """The run's metric CRS and its measured error: picked from the plain ``region``
    (``resolve_metric_crs``), checked over the area the run computes on, the region with
    its buffer and ``METRIC_CRS_REACH_M``. ``accept_distortion`` never applies to an
    auto-picked zone. The region loader and the region preview both ask here, so they
    refuse the same projections."""
    crs = resolve_metric_crs(region, configured)
    return crs, check_metric_crs(
        crs,
        measurement_domain(region, buffer_m + METRIC_CRS_REACH_M),
        accept_distortion=accept_distortion and configured is not None,
        auto_picked=configured is None,
    )


def validate_metric_crs(crs_id: str, *, setting: str = "metric_crs") -> str:
    """The normal form of ``crs_id``, ``EPSG:<digits>``, after proving it is a projected
    system in metres with x east and y north; callers store what this returns. The error
    names ``setting``, which holds it.

    A projected CRS is not necessarily metric: many national systems use feet, and a
    geographic CRS uses degrees. Callers pass distances named ``*_m`` and perform
    ordinary Cartesian arithmetic with them, so accepting either would silently change
    the requested scale rather than merely reduce precision.

    PostGIS files geometry under an EPSG number, so no other way to name a CRS is taken.
    The axes may be listed in either order (EPSG:5635 lists north first): every
    transformer uses ``always_xy``. That does not turn an axis that points south or west.

    Metres in the CRS are not yet metres on the ground: whether the CRS measures a
    given region true to scale is :func:`check_metric_crs`'s question, which needs
    the region.
    """
    import pyproj

    def refusal(problem: str) -> ValueError:
        return ValueError(
            f"{setting} {crs_id!r} {problem}. It must be an EPSG code of a projected "
            "system in metres, x east, y north."
        )

    code = crs_id.strip().upper()
    if re.fullmatch(r"EPSG:[1-9][0-9]*", code) is None:
        raise refusal("is not an EPSG code such as EPSG:32628")
    try:
        crs = pyproj.CRS.from_user_input(code)
    except pyproj.exceptions.CRSError as exc:
        raise refusal("is not a known CRS") from exc
    if not crs.is_projected:
        raise refusal("is not a projected system")
    if any(
        axis.unit_conversion_factor is None
        or not math.isclose(
            float(axis.unit_conversion_factor),
            1.0,
            rel_tol=0.0,
            abs_tol=1e-12,
        )
        for axis in crs.axis_info
    ):
        units = [axis.unit_name for axis in crs.axis_info]
        raise refusal(f"has axes in {units!r}")
    directions = [axis.direction for axis in crs.axis_info]
    if sorted(directions) != ["east", "north"]:
        raise refusal(f"has axes that point {directions!r}")
    return code


def resolve_metric_crs(geom: Any, configured: str | None) -> str:
    """The metric CRS to project ``geom`` into: ``configured`` when set, else an
    auto-picked UTM zone from the geometry's centroid.

    Picks only: ``configured`` is checked to be a usable code, not measured over
    ``geom`` (that is :func:`check_metric_crs`).
    """
    if configured is None:
        return _auto_utm_crs(geom)
    return validate_metric_crs(configured)


def buffer_polygon(
    geom: Any,
    distance_m: float,
    *,
    crs: str | None = None,
    quad_segs: int = DEFAULT_BUFFER_QUAD_SEGS,
) -> Any:
    """Buffer an EPSG:4326 polygon by ``distance_m`` metres; return EPSG:4326.

    The buffer is computed in a projected **metric** CRS (``crs``; auto-picked
    UTM zone from the centroid when ``None``) so the distance is true metres,
    then reprojected back to EPSG:4326. ``distance_m <= 0`` is a no-op. Rounded
    corners get ``quad_segs`` segments per quarter circle.

    Standard edge-effect-mitigation buffer (cf. legacy ``ST_Buffer`` in the
    projected CRS, OSMnx ``buffer_dist``).
    """
    if distance_m <= 0.0:
        return geom
    from ghsci.spatial.geo import transform_coords, transformer

    metric_crs = resolve_metric_crs(geom, crs)
    to_metric = transformer("EPSG:4326", metric_crs)
    buffered_metric = transform_coords(geom, to_metric.transform).buffer(
        distance_m, quad_segs=quad_segs
    )
    buffered = reproject_to_4326(buffered_metric, metric_crs)
    buffered = coerce_to_polygonal(buffered, context="buffered region")
    validate_lonlat_bounds(buffered, context="buffered region")
    return buffered


class SourceCrsBoundsError(ValueError):
    """The polygons of a vector file fall outside lon/lat once read in ``source_crs``.

    ``str()`` is the region's message; other callers word their own from the fields."""

    def __init__(
        self,
        region_message: str,
        *,
        bounds: tuple[float, float, float, float],
        source_crs: str,
        source_crs_used: bool = True,
        declared_file_crs: str | None = None,
    ) -> None:
        super().__init__(region_message)
        self.bounds = bounds
        self.source_crs = source_crs
        self.source_crs_used = source_crs_used
        self.declared_file_crs = declared_file_crs


class NoGeometryError(ValueError):
    """A vector file, or its chosen ``layer``, has no geometry: a table of attributes
    only (QGIS saves its ``layer_styles`` so into a GeoPackage). ``layer`` is the
    layer read, or ``None`` when none was chosen.

    ``str()`` is the region's message; other callers word their own from the fields."""

    def __init__(self, *, path: str, layer: str | None) -> None:
        where = f"layer {layer!r} of {path!r}" if layer is not None else repr(path)
        super().__init__(
            f"ROI: {where} has no geometry; it is a table of attributes only. "
            "Use a file (or layer) of polygons."
        )
        self.path = path
        self.layer = layer


@dataclass(frozen=True)
class VectorFeatures:
    """Rows of a vector file in EPSG:4326, plus how the file's CRS was resolved."""

    frame: geopandas.GeoDataFrame
    declared_file_crs: str | None
    source_crs: str | None
    source_crs_used: bool


def read_vector_features(
    path: str,
    *,
    layer: str | None,
    where: str | None,
    source_crs: str = "EPSG:4326",
    check_layers: Callable[[list[str]], None] | None = None,
) -> VectorFeatures:
    """Read a vector file's rows (optional ``layer`` + ``where`` filter) in EPSG:4326.

    ``source_crs`` is used ONLY when the file carries no CRS metadata (common
    for shapefiles that lost their ``.prj`` sidecar). A lon/lat bounds check on
    the frame's polygonal parts (a stray point or line is left to the caller)
    fails loud when the source CRS hint is wrong (e.g. a
    metre-coordinate file) instead of emitting garbage geometry.

    A ``where`` outside the filter grammar is a ``WhereError``, raised before the
    file is touched. ``check_layers``, when given, is then called with the names of the
    file's layers that have geometry (a GeoPackage's attribute tables, such as
    QGIS's ``layer_styles``, are left out) before any row is read: a caller that
    refuses some layouts does so there; with no ``layer`` chosen and one such layer,
    that layer is read. A file, or chosen layer, with no geometry is a
    ``NoGeometryError``; a chosen layer the file does not have is left to
    ``check_layers`` (which then gets no names when no layer has geometry).

    A filter that cannot be evaluated on the rows (``compile_where``), or that
    matches none of them, is a ``WhereError`` too.
    """
    import geopandas as gpd
    import numpy as np
    import pandas as pd

    # Check the filter BEFORE touching the filesystem: a malformed or unsafe
    # expression fails loud, without reading the file.
    tree = parse_where(where) if where is not None else None
    if check_layers is not None:
        listed = gpd.list_layers(path)
        names = listed["name"].tolist()
        types = listed["geometry_type"] if "geometry_type" in listed else None
        spatial = (
            names
            if types is None
            else [n for n, t in zip(names, types, strict=True) if pd.notna(t)]
        )
        if (layer is not None and layer in names and layer not in spatial) or (
            layer is None and names and not spatial
        ):
            raise NoGeometryError(path=path, layer=layer)
        check_layers(spatial)
        if layer is None and len(spatial) == 1 and len(names) > 1:
            layer = spatial[0]

    read_kwargs: dict[str, Any] = {}
    if layer is not None:
        read_kwargs["layer"] = layer
    gdf = gpd.read_file(path, **read_kwargs)
    if not isinstance(gdf, gpd.GeoDataFrame) or gdf.active_geometry_name is None:
        raise NoGeometryError(path=path, layer=layer)
    if tree is not None:
        try:
            mask = compile_where(tree, gdf)
            if not mask.any():
                raise WhereError("matched_nothing")
        except WhereError as exc:
            exc.where, exc.path = str(where), path
            raise
        gdf = gdf[mask]
    declared_file_crs = str(gdf.crs) if gdf.crs is not None else None
    source_crs_used = gdf.crs is None
    if source_crs_used:
        # No CRS metadata: interpret coordinates in the source CRS (rather than
        # blindly as lon/lat). The bounds check below catches a wrong guess.
        gdf = gdf.set_crs(source_crs)
    if gdf.crs.to_epsg() != 4326:
        gdf = gdf.to_crs("EPSG:4326")
    # Check only the polygonal parts of the rows (what coerce_to_polygonal keeps,
    # collections' polygons included): a stray out-of-range point/line is dropped
    # there, and a file with no polygon at all must fail with the "no polygonal
    # area" error, not a CRS hint.
    # One level down, as ``polygonal_parts``: a MultiPolygon's polygons bound what it
    # does, and a collection's (Multi)Polygons are kept, its lines and points not.
    parts = shapely.get_parts(np.asarray(gdf.geometry.array, dtype=object))
    polygonal = parts[
        np.isin(
            shapely.get_type_id(parts),
            (shapely.GeometryType.POLYGON, shapely.GeometryType.MULTIPOLYGON),
        )
        & ~shapely.is_empty(parts)
    ]
    if len(polygonal):
        box = shapely.geometry.box(*shapely.total_bounds(polygonal))
        try:
            validate_lonlat_bounds(box, context=f"polygon from {path!r}")
        except ValueError as exc:
            if source_crs_used:
                advice = (
                    "The file likely has no CRS metadata and is not in the "
                    f"configured source CRS ({source_crs!r}); add CRS metadata to "
                    "the file or set the spec's source_crs to the file's CRS."
                )
            else:
                advice = (
                    f"The file states {declared_file_crs} but its coordinates are "
                    "not in it; fix the file's coordinate system."
                )
            raise SourceCrsBoundsError(
                f"{exc} {advice}",
                bounds=box.bounds,
                source_crs=source_crs,
                source_crs_used=source_crs_used,
                declared_file_crs=declared_file_crs,
            ) from exc
    return VectorFeatures(
        frame=gdf,
        declared_file_crs=declared_file_crs,
        source_crs=source_crs if source_crs_used else None,
        source_crs_used=source_crs_used,
    )


def read_polygon_from_file_with_provenance(
    path: str,
    layer: str | None,
    where: str | None,
    *,
    source_crs: str = "EPSG:4326",
) -> FilePolygonResult:
    """Read a polygon (or polygons) from a vector file, apply optional
    ``layer`` + ``where`` filter, reproject to EPSG:4326, union into a single
    (Multi)Polygon. Returns the geometry plus CRS provenance.
    """
    features = read_vector_features(
        path, layer=layer, where=where, source_crs=source_crs
    )
    polygon = coerce_to_polygonal(
        features.frame.geometry.union_all(), context=f"polygon file {path!r}"
    )
    return FilePolygonResult(
        geometry=polygon,
        declared_file_crs=features.declared_file_crs,
        source_crs=features.source_crs,
        source_crs_used=features.source_crs_used,
    )


def geometry_from_wkt(wkt: str, crs: str = "EPSG:4326") -> Any:
    """Parse a WKT string to an EPSG:4326 polygon (reprojected from ``crs``)."""
    try:
        parsed = shapely.wkt.loads(wkt)
    except shapely.errors.ShapelyError as exc:
        # Surface a parse failure as ValueError (the ROI/service error class) so it
        # becomes a clean 400 — not a raw shapely GEOSException that would 500.
        raise ValueError(f"ROI: could not parse WKT — {exc}") from exc
    geom = reproject_to_4326(parsed, crs)
    geom = coerce_to_polygonal(geom, context="WKT geometry")
    validate_lonlat_bounds(geom, context="WKT geometry")
    return geom


def geometry_from_geojson(obj: dict[str, Any]) -> Any:
    """Build an EPSG:4326 polygon from a GeoJSON geometry / Feature /
    FeatureCollection (RFC 7946 coordinates are EPSG:4326)."""

    def _shape(g: Any) -> Any:
        # Surface a malformed geometry as ValueError (clean 400), never a raw
        # shapely error that would 500.
        try:
            return shapely.geometry.shape(g)
        except (shapely.errors.ShapelyError, TypeError, KeyError, ValueError) as exc:
            raise ValueError(f"ROI: invalid GeoJSON geometry — {exc}") from exc

    obj_type = obj.get("type")
    if obj_type == "FeatureCollection":
        geoms = [
            _shape(f["geometry"])
            for f in obj.get("features", [])
            if f.get("geometry") is not None
        ]
        if not geoms:
            raise ValueError("ROI: GeoJSON FeatureCollection has no geometries.")
        geom = shapely.ops.unary_union(geoms)
    elif obj_type == "Feature":
        if obj.get("geometry") is None:
            # RFC 7946 §3.2 allows an "unlocated" Feature with null geometry —
            # raise ValueError (not the AttributeError shapely.shape(None) gives)
            # so the failure class matches every other ROI validation path.
            raise ValueError("ROI: GeoJSON Feature has a null geometry.")
        geom = _shape(obj["geometry"])
    else:
        geom = _shape(obj)
    geom = coerce_to_polygonal(geom, context="GeoJSON geometry")
    validate_lonlat_bounds(geom, context="GeoJSON geometry")
    return geom


def attribute_columns(frame: Any) -> tuple[str, ...]:
    """The names of a frame's attribute columns: every column but its geometry
    column, whatever that column is called."""
    return tuple(str(c) for c in frame.columns if c != frame.geometry.name)


__all__ = [
    "AnalysisRegionOverlap",
    "attribute_columns",
    "buffer_polygon",
    "coerce_to_polygonal",
    "densify_region",
    "densify_segment_length_m",
    "DENSIFY_AREA_RTOL",
    "FilePolygonResult",
    "geodesic_area_km2",
    "geodesic_polygonal_area_km2",
    "ground_area_km2",
    "geometry_from_geojson",
    "geometry_from_wkt",
    "check_metric_crs",
    "distance_error",
    "measurement_domain",
    "METRIC_CRS_ACCEPTED_MAX_ERROR",
    "METRIC_CRS_MAX_SCALE_ERROR",
    "MetricCrsError",
    "NoGeometryError",
    "planar_area_km2",
    "SourceCrsBoundsError",
    "read_vector_features",
    "read_polygon_from_file_with_provenance",
    "reproject_to_4326",
    "to_4326_densified",
    "to_4326_densified_many",
    "transform_densified",
    "VectorFeatures",
    "refuse_antimeridian",
    "region_metric_crs",
    "validate_metric_crs",
    "validate_lonlat_bounds",
]
