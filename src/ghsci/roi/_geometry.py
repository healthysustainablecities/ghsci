"""Pure-geometry helpers for resolving a Region of Interest to a polygon.

Everything here outputs an EPSG:4326 shapely (Multi)Polygon, coerced to its
polygonal area. No ghsci coupling — depends only on shapely / geopandas /
pyproj.
"""

from __future__ import annotations

import ast
import io
import math
import tokenize
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING, Any, NoReturn

import shapely
import shapely.errors
import shapely.geometry
import shapely.ops
import shapely.prepared
import shapely.wkt
from shapely.geometry.base import BaseMultipartGeometry
from shapely.geometry.polygon import orient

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
    from ghsci.spatial.geo import _transformer

    return _transformer(crs_id, "EPSG:4326").transform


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

    def geodesic_area(segment_m: float | None) -> float:
        source = (
            sample_geom
            if segment_m is None
            else shapely.segmentize(sample_geom, max_segment_length=segment_m)
        )
        return geodesic_polygonal_area_km2(shapely.ops.transform(transform, source))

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
    return shapely.ops.transform(_to_4326_transform(source_crs), source)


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
    already array-native; ``shapely.ops.transform`` hands it one geometry's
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


# Safe grammar for the ``where`` row filter (passed to ``DataFrame.query``,
# which evaluates Python with the python engine — arbitrary calls / attribute
# access / ``@``-locals would otherwise be a code-injection sink). We allow only
# comparisons of columns/literals combined with and/or/not (& / |), and reject
# everything else by AST-node allowlist rather than a leaky string blacklist.
# ``is`` / ``is not`` are left out: pandas never evaluates them.
_ALLOWED_WHERE_NODES: tuple[type[ast.AST], ...] = (
    ast.Expression,
    ast.BoolOp,
    ast.And,
    ast.Or,
    ast.UnaryOp,
    ast.Not,
    ast.USub,
    ast.UAdd,
    ast.Invert,
    ast.BinOp,
    ast.BitAnd,
    ast.BitOr,
    ast.Compare,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.List,
    ast.Tuple,
)


class WhereInvalidError(ValueError):
    """A ``where`` filter outside the safe grammar (``validate_where_expression``).
    ``reason`` says what is wrong: the parser's message, or the construct refused.

    ``str()`` is the region's message; other callers word their own from the fields."""

    def __init__(self, message: str, *, where: str, reason: str) -> None:
        super().__init__(message)
        self.where = where
        self.reason = reason


def validate_where_expression(where: str, *, context: str = "ROI") -> None:
    """Raise ``WhereInvalidError`` unless ``where`` is a safe column-comparison filter
    (see ``parse_where_expression``)."""
    parse_where_expression(where, context=context)


def parse_where_expression(where: str, *, context: str = "ROI") -> ast.Expression:
    """The parsed ``where``; raise ``WhereInvalidError`` unless ``where`` is a safe column-comparison filter.

    The grammar is comparisons of columns to literals (or other columns),
    combined with ``and`` / ``or`` / ``not`` (and ``&`` / ``|``) and ``in``
    lists — e.g. ``admin_level >= 8 and country == "ES"``. Function calls,
    attribute access (``.str.contains``), ``@``-locals, and backtick column
    names are rejected: they are unnecessary for selecting a region polygon and
    are the route to code execution through ``DataFrame.query``.

    ``context`` names the setting in the message (the report's boundary layers
    take the same filter).
    """
    try:
        tree = ast.parse(where, mode="eval")
    except SyntaxError as exc:
        raise WhereInvalidError(
            f"{context}: where filter {where_excerpt(where)} is not a valid column-comparison "
            f"expression ({exc.msg}). Use comparisons of columns to literals "
            'combined with and/or — e.g. admin_level >= 8 and country == "ES". '
            "Column names must be plain identifiers (no spaces/backticks).",
            where=where,
            reason=exc.msg,
        ) from exc
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_WHERE_NODES):
            construct = type(node).__name__
            raise WhereInvalidError(
                f"{context}: where filter {where_excerpt(where)} uses a disallowed construct "
                f"({construct}). Only column/literal comparisons "
                "combined with and/or/not are allowed — function calls, "
                "attribute access, and @-variables are rejected for safety.",
                where=where,
                reason=f"{construct} is not allowed",
            )
    return tree


#: GDAL's comparison words, as the region grammar spells them.
_SQL_WORDS = {"AND": "and", "OR": "or", "NOT": "not", "IN": "in"}
_PANDAS_BOOLEANS = {"&": "and", "|": "or"}


def respell_where(where: str, *, from_gdal: bool = False) -> str | None:
    """``where`` with its tokens respelled, or None when it does not tokenize (or,
    ``from_gdal``, is not in GDAL's comparison subset).

    By default only ``&`` / ``|`` become ``and`` / ``or``, as pandas does before it
    parses a ``query`` / ``eval`` (``_pandas_booleans``): the result parses to the
    tree pandas evaluates (``a >= 8 & b == "ES"`` is ``(a >= 8) and (b == "ES")``,
    not Python's ``a >= (8 & b) == "ES"``).

    ``from_gdal`` instead reads GDAL's comparison subset (``=``, ``<>``, ``AND``,
    ``OR``, ``NOT``, ``IN``, ``'…'`` strings with ``''`` for a quote) and writes it
    in the region grammar (``_gdal_comparisons``). It only respells: the result is
    validated like any other filter, so nothing more is allowed.

    Comments are dropped in both modes, on purpose: ``#`` is not comment syntax in
    GDAL/OGR SQL, so no valid legacy filter carries one."""
    tokens = _where_tokens(where)
    if tokens is None:
        return None
    pieces = _gdal_comparisons(tokens) if from_gdal else _pandas_booleans(tokens)
    if pieces is None:
        return None
    return " ".join(piece for piece in pieces if piece.strip())


def _where_tokens(where: str) -> list[tokenize.TokenInfo] | None:
    """``where``'s Python tokens, or None when it does not tokenize."""
    try:
        return list(tokenize.generate_tokens(io.StringIO(where.strip()).readline))
    except (tokenize.TokenError, SyntaxError):
        return None


def _pandas_booleans(tokens: list[tokenize.TokenInfo]) -> list[str]:
    """``tokens`` written out with ``&`` / ``|`` as ``and`` / ``or``, comments
    dropped."""
    pieces: list[str] = []
    for token in tokens:
        kind, text = token.type, token.string
        if kind == tokenize.COMMENT:
            text = ""
        elif kind == tokenize.OP and text in _PANDAS_BOOLEANS:
            text = _PANDAS_BOOLEANS[text]
        pieces.append(text)
    return pieces


def _gdal_comparisons(tokens: list[tokenize.TokenInfo]) -> list[str] | None:
    """``tokens`` read as GDAL's comparison subset and written in the region
    grammar, comments dropped; None for a string GDAL would not read as one."""
    pieces: list[str] = []
    literal: str | None = None  # the string just written, which '' continues
    end = (0, 0)
    for token in tokens:
        kind, text = token.type, token.string
        if kind == tokenize.COMMENT:
            text = ""
        elif kind == tokenize.STRING:
            if len(text) < 2 or text[0] != "'" or text[-1] != "'":
                return None  # "…" is an identifier in SQL; prefixes are Python's
            value = text[1:-1]  # SQL has no backslash escapes
            if literal is not None and token.start == end:
                literal += "'" + value
                pieces[-1] = repr(literal)
            else:
                literal = value
                pieces.append(repr(value))
            end = token.end
            continue
        else:
            literal = None
            if kind == tokenize.OP and text == "=":
                text = "=="
            elif kind == tokenize.OP and text == "<>":  # one token before 3.13
                text = "!="
            elif (
                kind == tokenize.OP
                and text == ">"
                and pieces[-1:] == ["<"]
                and token.start == end
            ):
                pieces[-1], text = "!=", ""
            elif kind == tokenize.NAME and text.upper() in _SQL_WORDS:
                text = _SQL_WORDS[text.upper()]
        pieces.append(text)
        end = token.end
    return pieces


def parse_where_as_pandas(where: str) -> ast.Expression:
    """The tree pandas evaluates for a ``where`` that ``parse_where_expression``
    accepted: ``&`` / ``|`` read as ``and`` / ``or`` (``respell_where``). Bit
    operators stay logical: ``(code & 4) > 0`` is ``(code and 4) > 0``."""
    respelled = respell_where(where)
    if respelled is None:  # it parsed, so it tokenizes
        return ast.parse(where, mode="eval")
    return ast.parse(respelled, mode="eval")


_LOGICAL_BINOPS = (ast.BitAnd, ast.BitOr, ast.BitXor)


def _is_logical(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.BoolOp)
        or (isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not | ast.Invert))
        or (isinstance(node, ast.BinOp) and isinstance(node.op, _LOGICAL_BINOPS))
    )


def _operands(node: ast.AST) -> list[ast.AST]:
    if isinstance(node, ast.BoolOp):
        return list(node.values)
    if isinstance(node, ast.UnaryOp):
        return [node.operand]
    if isinstance(node, ast.BinOp):
        return [node.left, node.right]
    return []


def first_non_condition(
    tree: ast.Expression, is_condition_name: Callable[[str], bool]
) -> ast.AST | None:
    """The first part of a parsed ``where`` that is not a true/false condition, or
    ``None``. The whole expression, and each operand of every ``and`` / ``or`` /
    ``not`` / ``&`` / ``|`` / ``^`` / ``~`` anywhere in it (inside a comparison too:
    ``(pop and flag) == True``), must be a comparison, another such logical
    operation, a boolean constant, or a ``Name`` for which ``is_condition_name``
    holds (a boolean column). pandas would otherwise take a number column bitwise
    and a text column by truthiness. Walked without recursion (``ast.walk``): a long
    chain of ``|`` nests deeply."""

    def is_condition(node: ast.AST) -> bool:
        return (
            _is_logical(node)
            or isinstance(node, ast.Compare)
            or (isinstance(node, ast.Constant) and isinstance(node.value, bool))
            or (isinstance(node, ast.Name) and is_condition_name(node.id))
        )

    if not is_condition(tree.body):
        return tree.body
    for node in ast.walk(tree):
        if _is_logical(node):
            for operand in _operands(node):
                if not is_condition(operand):
                    return operand
    return None


WHERE_EXCERPT_LENGTH = 80


def where_excerpt(text: str, *, quoted: bool = True) -> str:
    """``text`` as quoted in a message: at most the first 80 characters, then ``…``.
    Not ``quoted``: the same, escaped as quoted, without the quotes (for a message
    that sets it in backticks)."""
    if len(text) > WHERE_EXCERPT_LENGTH:
        text = text[:WHERE_EXCERPT_LENGTH] + "\u2026"
    excerpt = repr(text)
    return excerpt if quoted else excerpt[1:-1]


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

    Corner-only: fine for a region polygon or a buffer, whose edges carry no implied
    curvature. A *grid cell* out of a projected CRS must go through
    ``to_4326_densified`` instead — see the note on ``geodesic_area_km2``."""
    if _is_epsg_4326(src_crs):
        return geom
    return shapely.ops.transform(_to_4326_transform(src_crs), geom)


def validate_lonlat_bounds(geom: Any, *, context: str) -> None:
    """Raise unless a final EPSG:4326 geometry has valid lon/lat bounds."""
    min_x, min_y, max_x, max_y = geom.bounds
    if not (-180.0 <= min_x and max_x <= 180.0 and -90.0 <= min_y and max_y <= 90.0):
        raise ValueError(
            f"ROI: {context} has EPSG:4326 bounds "
            f"({min_x:.1f}, {min_y:.1f}, {max_x:.1f}, {max_y:.1f}) outside valid "
            "lon/lat ranges. Check the source CRS and geometry coordinates."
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
"""How far a metric CRS's scale may stray from 1 anywhere on the region: 0.5 %, along
a meridian (|h - 1|) or a parallel (|k - 1|). UTM keeps within 0.04 % on its central
meridian and about 0.1 % at the edge of its zone at the equator, its worst place;
Web Mercator measures London 1.61 and Bergen 2.02 times too long."""

METRIC_CRS_MAX_ANGULAR_DISTORTION_DEG: float = math.degrees(
    2.0 * math.asin(METRIC_CRS_MAX_SCALE_ERROR)
)
"""How far a metric CRS may bend angles (Tissot's ω): the 0.57° that a 0.5 % stretch
one way and a 0.5 % squeeze the other produce. A conformal CRS bends none; Equal
Earth bends 13.5° in London, which turns a buffer into an ellipse."""

_WORLD_LON_SPAN_DEG = 180.0
"""An area of use this wide in longitude is a world CRS's, not a place's."""


class MetricCrsError(ValueError):
    """A configured metric CRS that cannot measure the region in true metres.

    ``error_code`` is the subtype the run-failure screen routes to Settings › Region ›
    Map projection on; ``suggested_crs`` is the region's UTM zone, which the message
    offers instead and which an empty ``metric_crs`` picks."""

    error_code = "metric_crs_invalid"

    def __init__(self, message: str, *, suggested_crs: str) -> None:
        super().__init__(message)
        self.suggested_crs = suggested_crs


@dataclass(frozen=True)
class ScaleDistortion:
    """A CRS's scale at the point of a region where it strays furthest from true."""

    lon: float
    lat: float
    meridional_scale: float
    """h: how many projected metres one metre along the meridian becomes."""
    parallel_scale: float
    """k: the same along the parallel."""
    angular_distortion_deg: float
    """Tissot's ω: the most an angle is bent, in degrees."""

    @property
    def within_tolerance(self) -> bool:
        """Whether distances and angles here are within the metric CRS limits. A
        point outside the projection's domain (non-finite factors) is not."""
        return (
            abs(self.meridional_scale - 1.0) <= METRIC_CRS_MAX_SCALE_ERROR
            and abs(self.parallel_scale - 1.0) <= METRIC_CRS_MAX_SCALE_ERROR
            and self.angular_distortion_deg <= METRIC_CRS_MAX_ANGULAR_DISTORTION_DEG
        )


def _region_points(geom: Any) -> list[tuple[float, float]]:
    """The four corners of ``geom``'s bounding box and its centroid, as (lon, lat).

    A projection's scale grows monotonically away from its line or point of true
    scale, so its extremes over a region fall at the corners of the region's box."""
    min_x, min_y, max_x, max_y = (float(v) for v in geom.bounds)
    centroid = geom.centroid
    return [
        (min_x, min_y),
        (min_x, max_y),
        (max_x, min_y),
        (max_x, max_y),
        (float(centroid.x), float(centroid.y)),
    ]


def scale_distortion(crs_id: str, geom: Any) -> ScaleDistortion:
    """``crs_id``'s scale factors where they are worst over ``geom`` (EPSG:4326),
    measured with ``pyproj.Proj.get_factors`` at its corners and centroid."""
    import numpy as np
    import pyproj

    points = _region_points(geom)
    try:
        factors = pyproj.Proj(pyproj.CRS.from_user_input(crs_id)).get_factors(
            np.array([lon for lon, _ in points]), np.array([lat for _, lat in points])
        )
    except pyproj.exceptions.ProjError:
        # No forward projection to measure: as unusable as a point outside it.
        lon, lat = points[-1]
        return ScaleDistortion(lon, lat, math.nan, math.nan, math.nan)
    measured = [
        ScaleDistortion(
            lon=lon,
            lat=lat,
            meridional_scale=float(h),
            parallel_scale=float(k),
            angular_distortion_deg=float(omega),
        )
        for (lon, lat), h, k, omega in zip(
            points,
            np.asarray(factors.meridional_scale, dtype=float),
            np.asarray(factors.parallel_scale, dtype=float),
            np.asarray(factors.angular_distortion, dtype=float),
            strict=True,
        )
    ]

    def excess(point: ScaleDistortion) -> float:
        values = (
            abs(point.meridional_scale - 1.0) / METRIC_CRS_MAX_SCALE_ERROR,
            abs(point.parallel_scale - 1.0) / METRIC_CRS_MAX_SCALE_ERROR,
            point.angular_distortion_deg / METRIC_CRS_MAX_ANGULAR_DISTORTION_DEG,
        )
        return math.inf if not all(math.isfinite(v) for v in values) else max(values)

    return max(measured, key=excess)


def _area_holds(
    bounds: tuple[float, float, float, float], lon: float, lat: float
) -> bool:
    """Whether an area of use's ``(west, south, east, north)`` holds a point."""
    west, south, east, north = bounds
    # area_of_use bounds can wrap the antimeridian (west > east) for a CRS centred
    # on 180° — accept lon on either side of the wrap in that case.
    if west <= east:
        in_lon = west <= lon <= east
    else:
        in_lon = lon >= west or lon <= east
    return in_lon and south <= lat <= north


def _made_for(bounds: tuple[float, float, float, float], geom: Any) -> bool:
    """Whether a CRS with this area of use is made for the place ``geom`` covers:
    an area narrower than half the world that holds every corner of the region."""
    west, _south, east, _north = bounds
    lon_span = east - west if west <= east else 360.0 - (west - east)
    return lon_span < _WORLD_LON_SPAN_DEG and all(
        _area_holds(bounds, lon, lat) for lon, lat in _region_points(geom)[:4]
    )


def assert_crs_covers(crs_id: str, geom: Any) -> None:
    """Raise :class:`MetricCrsError` unless ``crs_id`` can measure ``geom`` in true
    metres. Two checks, each naming the region's UTM zone when it fails:

    **Coverage.** The CRS's declared area of use must contain ``geom``'s centroid. A
    metric CRS chosen for the wrong region — e.g. a far UTM zone (Turin at 7.7°E
    projected into EPSG:32628 / UTM 28N, valid ~18°W–12°W) — pushes most of the AOI
    outside the projection's domain, where pyproj returns **infinity**. Any consumer
    that projects ``geom`` into ``crs_id`` (the street network's ``target_crs``, the
    region buffer) then produces inf/NaN coordinates. Failing loudly here beats
    silently persisting garbage geometry.

    **Scale.** A CRS made for the place — a UTM zone, a national grid, the CRS legacy
    GHSCI names for a study region, whose area of use EPSG draws around the whole
    region — is the operator's choice and is taken as it is (legacy GHSCI's Las
    Palmas CRS, EPSG:5635, is equal-area and measures the city 0.985 / 1.017). Any
    other — a world CRS, whose area of use covers everything and so proves nothing,
    or a regional one the region spills out of — must measure the region within
    ``METRIC_CRS_MAX_SCALE_ERROR`` and bend angles by no more than
    ``METRIC_CRS_MAX_ANGULAR_DISTORTION_DEG`` at its corners and centroid
    (:func:`scale_distortion`). Web Mercator stretches London 1.61 times, Equal
    Earth 0.889 / 1.125; buffers, sample-point spacing, snapping gates and metric
    grids would all come out that much off on the ground.
    """
    import pyproj

    crs = pyproj.CRS.from_user_input(crs_id)
    aou = crs.area_of_use
    if aou is not None:
        centroid = geom.centroid
        lon, lat = float(centroid.x), float(centroid.y)
        if not _area_holds(aou.bounds, lon, lat):
            utm = _auto_utm_crs(geom)
            raise MetricCrsError(
                f"metric_crs {crs_id} ({aou.name}) does not cover this region "
                f"(centroid lon={lon:.3f}°, lat={lat:.3f}°): projecting into it "
                f"yields invalid (infinite) coordinates. Use the local UTM zone "
                f"{utm}, or clear metric_crs to auto-pick it.",
                suggested_crs=utm,
            )
        if _made_for(aou.bounds, geom):
            return
    worst = scale_distortion(crs_id, geom)
    if worst.within_tolerance:
        return
    utm = _auto_utm_crs(geom)
    if not all(
        math.isfinite(v)
        for v in (
            worst.meridional_scale,
            worst.parallel_scale,
            worst.angular_distortion_deg,
        )
    ):
        raise MetricCrsError(
            f"metric_crs {crs_id} ({crs.name}) does not cover this region: it has "
            f"no scale at lon={worst.lon:.3f}°, lat={worst.lat:.3f}°, so projecting "
            f"into it yields invalid (infinite) coordinates. Use the local UTM zone "
            f"{utm}, or clear metric_crs to auto-pick it.",
            suggested_crs=utm,
        )
    bend = (
        f", and angles bend by {worst.angular_distortion_deg:.1f}°"
        if worst.angular_distortion_deg >= 0.05
        else ""
    )
    raise MetricCrsError(
        f"metric_crs {crs_id} ({crs.name}) does not measure this region true to "
        f"scale: at lon={worst.lon:.3f}°, lat={worst.lat:.3f}° one metre on the "
        f"ground is {worst.meridional_scale:.3f} m along the meridian and "
        f"{worst.parallel_scale:.3f} m along the parallel{bend} (a metric CRS may "
        f"stray {METRIC_CRS_MAX_SCALE_ERROR:.1%} and bend angles "
        f"{METRIC_CRS_MAX_ANGULAR_DISTORTION_DEG:.2f}°). Buffers, sample-point "
        f"spacing, snapping distances and grid cells would be off by as much. Use "
        f"the local UTM zone {utm}, or clear metric_crs to auto-pick it.",
        suggested_crs=utm,
    )


def validate_metric_crs(crs_id: str) -> str:
    """Return ``crs_id`` after proving its horizontal coordinates are metres.

    A projected CRS is not necessarily metric: many national systems use feet, and a
    geographic CRS uses degrees. Callers pass distances named ``*_m`` and perform
    ordinary Cartesian arithmetic with them, so accepting either would silently change
    the requested scale rather than merely reduce precision.

    Metres in the CRS are not yet metres on the ground: whether the CRS measures a
    given region true to scale is :func:`assert_crs_covers`'s question, which needs
    the region (``resolve_metric_crs`` asks both).
    """
    import pyproj

    try:
        crs = pyproj.CRS.from_user_input(crs_id)
    except pyproj.exceptions.CRSError as exc:
        raise ValueError(f"metric_crs {crs_id!r} is not a valid CRS.") from exc
    if not crs.is_projected:
        raise ValueError(
            f"metric_crs {crs_id!r} must be a projected CRS with metre units; "
            "geographic longitude/latitude coordinates are angular."
        )
    horizontal_axes = crs.axis_info[:2]
    if len(horizontal_axes) != 2 or any(
        axis.unit_conversion_factor is None
        or not math.isclose(
            float(axis.unit_conversion_factor),
            1.0,
            rel_tol=0.0,
            abs_tol=1e-12,
        )
        for axis in horizontal_axes
    ):
        units = [axis.unit_name for axis in horizontal_axes]
        raise ValueError(
            f"metric_crs {crs_id!r} must use metres on both horizontal axes; "
            f"got units {units!r}."
        )
    return crs_id


def resolve_metric_crs(geom: Any, configured: str | None) -> str:
    """The metric CRS to project ``geom`` into: ``configured`` when set, else an
    auto-picked UTM zone from the geometry's centroid.

    When ``configured`` is set, assert it is in metres and actually covers ``geom``
    first — a far/wrong zone (e.g. a region-specific CRS carried over to a distant
    region) projects coordinates to infinity, and a world CRS such as Web Mercator
    stretches distances away from the equator; ``assert_crs_covers`` guards both.
    Fail loud with the correct local zone rather than emit garbage; an
    auto-picked zone always fits. Folds the ``configured or _auto_utm_crs`` +
    conditional-assert idiom shared by ``buffer_polygon``, ``NetworkLoader``'s
    ``target_crs`` resolution, and ``OpenSpaceLoader``'s ``metric_crs``.
    """
    if configured is None:
        return _auto_utm_crs(geom)
    validate_metric_crs(configured)
    assert_crs_covers(configured, geom)
    return configured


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
    from ghsci.spatial.geo import _transformer

    metric_crs = resolve_metric_crs(geom, crs)
    to_metric = _transformer("EPSG:4326", metric_crs)
    buffered_metric = shapely.ops.transform(to_metric.transform, geom).buffer(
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


class WhereMatchedNothingError(ValueError):
    """A ``where`` filter selected no row of a vector file.

    ``str()`` is the region's message; other callers word their own."""

    def __init__(self, where: str, *, path: str) -> None:
        super().__init__(
            f"ROI: where filter {where_excerpt(where)} matched zero rows in {path!r}. "
            "Check the filter expression — safe column-comparison grammar."
        )


class WhereFilterError(ValueError):
    """A ``where`` filter could not be evaluated on a vector file's rows: it compares
    a column with a value of another type (``pop > 'x'`` on a number column), so
    pandas raises ``TypeError``; or it is not a true/false condition at all (a bare
    column, or a number or text column as an operand of ``and`` / ``or``),
    ``not_a_condition``, with ``operand`` the part that is not one when that is not
    the whole filter; or pandas cannot evaluate it, a comparison it cannot make
    (``pop > (1, 2, 3)``) or a chain too long for its recursion, ``too_long``.
    ``reason`` is the error's message.

    ``str()`` is the region's message; other callers word their own from the fields."""

    def __init__(
        self,
        where: str,
        *,
        path: str,
        reason: str,
        not_a_condition: bool = False,
        operand: str | None = None,
        too_long: bool = False,
        number_column: str | None = None,
    ) -> None:
        if too_long:
            advice = "Write a shorter filter."
        elif number_column is not None:
            advice = (
                f"Write a comparison, such as `{number_column} == 1` "
                "(a true/false column with blanks reads as numbers)."
            )
        elif not_a_condition:
            advice = "Write a comparison, such as kind == 'district'."
        else:
            advice = "Compare each column with a value of its own type."
        super().__init__(
            f"ROI: where filter {where_excerpt(where)} cannot be evaluated on {path!r} "
            f"({reason}). {advice}"
        )
        self.where = where
        self.path = path
        self.reason = reason
        self.not_a_condition = not_a_condition
        self.operand = operand
        self.too_long = too_long
        self.number_column = number_column


class WhereUnknownColumnError(ValueError):
    """A ``where`` filter names a column the vector file does not have (pandas
    raises ``UndefinedVariableError``, a ``NameError``). ``columns`` are the file's
    attribute columns, in file order.

    ``str()`` is the region's message; other callers word their own from the fields."""

    def __init__(self, where: str, *, path: str, columns: tuple[str, ...]) -> None:
        super().__init__(
            f"ROI: where filter {where_excerpt(where)} names a column {path!r} does not have. "
            f"It has: {', '.join(columns)}."
        )
        self.where = where
        self.path = path
        self.columns = columns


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

    An unsafe ``where`` is a ``WhereInvalidError``, raised before the file is
    touched. ``check_layers``, when given, is then called with the names of the
    file's layers that have geometry (a GeoPackage's attribute tables, such as
    QGIS's ``layer_styles``, are left out) before any row is read: a caller that
    refuses some layouts does so there; with no ``layer`` chosen and one such layer,
    that layer is read. A file, or chosen layer, with no geometry is a
    ``NoGeometryError``; a chosen layer the file does not have is left to
    ``check_layers`` (which then gets no names when no layer has geometry).

    A filter that is not a true/false condition, has an operand of ``and`` / ``or``
    that is not one (``first_non_condition``), or that pandas cannot evaluate is a
    ``WhereFilterError``.
    """
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    from pandas.errors import UndefinedVariableError

    # Validate the filter BEFORE touching the filesystem: ``query`` is an eval
    # sink, so a malformed/unsafe expression must fail loud, not read the file.
    if where is not None:
        parse_where_expression(where)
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
    if where is not None:
        # The operands are pandas' (``&`` / ``|`` below a comparison), on the tree
        # it evaluates; the grammar was checked on the plain parse.
        tree = parse_where_as_pandas(where)
        columns = gdf.columns

        def is_bool_column(name: str) -> bool:
            return name in columns and pd.api.types.is_bool_dtype(gdf[name].dtype)

        def refuse_non_condition(part: ast.AST) -> NoReturn:
            number_column = (
                part.id
                if isinstance(part, ast.Name)
                and part.id in columns
                and pd.api.types.is_numeric_dtype(gdf[part.id].dtype)
                else None
            )
            if part is tree.body:
                raise WhereFilterError(
                    where,
                    path=path,
                    reason=(
                        "it is not a true/false condition (e.g. `kind == 'district'`)"
                    ),
                    not_a_condition=True,
                    number_column=number_column,
                )
            operand = ast.unparse(part)
            raise WhereFilterError(
                where,
                path=path,
                reason=(
                    f"`{where_excerpt(operand, quoted=False)}` is not a true/false condition "
                    "(e.g. `kind == 'district'`)"
                ),
                not_a_condition=True,
                operand=operand,
                number_column=number_column,
            )

        # Before pandas evaluates it (a text operand is taken by truthiness): a name
        # that is not a column is left to ``eval``, which knows unknown ones.
        part = first_non_condition(
            tree, lambda name: name not in columns or is_bool_column(name)
        )
        if part is not None:
            refuse_non_condition(part)
        try:
            mask = gdf.eval(where)
        except TypeError as exc:
            raise WhereFilterError(where, path=path, reason=str(exc)) from exc
        except RecursionError as exc:
            raise WhereFilterError(
                where,
                path=path,
                reason="it is too long to evaluate",
                too_long=True,
            ) from exc
        except NotImplementedError as exc:
            # The grammar admits it but pandas cannot evaluate it as a condition
            # (``flag and 3``, ``code | 1``: a bool op on a scalar).
            raise WhereFilterError(
                where,
                path=path,
                reason=(
                    f"it is not a true/false condition ({exc}; "
                    "e.g. `kind == 'district'`)"
                ),
                not_a_condition=True,
            ) from exc
        except UndefinedVariableError as exc:
            raise WhereUnknownColumnError(
                where, path=path, columns=attribute_columns(gdf)
            ) from exc
        except ValueError as exc:
            # A comparison pandas cannot make (``pop > (1, 2, 3)``: lengths differ).
            raise WhereFilterError(where, path=path, reason=str(exc)) from exc
        # A name pandas resolved that is not a column (the index) is no condition.
        part = first_non_condition(tree, is_bool_column)
        if part is not None:
            refuse_non_condition(part)
        if not (
            isinstance(mask, pd.Series)
            and pd.api.types.is_bool_dtype(mask.dtype)
            and len(mask) == len(gdf)
        ):
            raise WhereFilterError(
                where,
                path=path,
                reason="it is not a true/false condition (e.g. `kind == 'district'`)",
                not_a_condition=True,
            )
        gdf = gdf[mask.fillna(False).astype(bool)]
        if len(gdf) == 0:
            raise WhereMatchedNothingError(where, path=path)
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
    "densify_segment_length_m",
    "DENSIFY_AREA_RTOL",
    "FilePolygonResult",
    "geodesic_area_km2",
    "geodesic_polygonal_area_km2",
    "geometry_from_geojson",
    "geometry_from_wkt",
    "METRIC_CRS_MAX_ANGULAR_DISTORTION_DEG",
    "METRIC_CRS_MAX_SCALE_ERROR",
    "MetricCrsError",
    "NoGeometryError",
    "planar_area_km2",
    "SourceCrsBoundsError",
    "WhereFilterError",
    "WhereInvalidError",
    "WhereUnknownColumnError",
    "WhereMatchedNothingError",
    "read_vector_features",
    "read_polygon_from_file_with_provenance",
    "respell_where",
    "reproject_to_4326",
    "scale_distortion",
    "ScaleDistortion",
    "to_4326_densified",
    "to_4326_densified_many",
    "transform_densified",
    "VectorFeatures",
    "validate_metric_crs",
    "validate_lonlat_bounds",
    "validate_where_expression",
]
