"""Pure-geometry helpers for resolving a Region of Interest to a polygon.

Everything here outputs an EPSG:4326 shapely (Multi)Polygon, coerced to its
polygonal area. No ghsci coupling — depends only on shapely / geopandas /
pyproj.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import shapely.geometry
import shapely.ops
from shapely.geometry.base import BaseMultipartGeometry

# Default acquisition buffer (metres): the legacy GHSCI v0 ``study_buffer``.
# Single source of truth for the ``region.buffer_m`` / RegionLoaderParams default
# so the value lives in exactly one place. Buffering is an roi concern, and this
# module is a leaf both ``settings`` and ``loaders`` import — no import cycle.
LEGACY_STUDY_BUFFER_M: float = 1600.0


@lru_cache(maxsize=1)
def _geod() -> Any:
    """The shared WGS84 ``Geod`` (created once; pyproj imported lazily to match
    this module's no-top-level-pyproj style)."""
    from pyproj import Geod

    return Geod(ellps="WGS84")


def geodesic_area_km2(geom: Any) -> float:
    """Geodesic area of an EPSG:4326 shapely geometry, in km².

    Single source of truth for the ``abs(Geod.geometry_area_perimeter(g)[0]) /
    1e6`` computation reused by ``population_per_sqkm``, the region covariates,
    and ``RasterGridLoader``."""
    return abs(float(_geod().geometry_area_perimeter(geom)[0])) / 1_000_000.0


# Safe grammar for the ``where`` row filter (passed to ``DataFrame.query``,
# which evaluates Python with the python engine — arbitrary calls / attribute
# access / ``@``-locals would otherwise be a code-injection sink). We allow only
# comparisons of columns/literals combined with and/or/not (& / |), and reject
# everything else by AST-node allowlist rather than a leaky string blacklist.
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
    ast.Is,
    ast.IsNot,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.List,
    ast.Tuple,
)


def validate_where_expression(where: str) -> None:
    """Raise ``ValueError`` unless ``where`` is a safe column-comparison filter.

    The grammar is comparisons of columns to literals (or other columns),
    combined with ``and`` / ``or`` / ``not`` (and ``&`` / ``|``) and ``in``
    lists — e.g. ``admin_level >= 8 and country == "ES"``. Function calls,
    attribute access (``.str.contains``), ``@``-locals, and backtick column
    names are rejected: they are unnecessary for selecting a region polygon and
    are the route to code execution through ``DataFrame.query``.
    """
    try:
        tree = ast.parse(where, mode="eval")
    except SyntaxError as exc:
        raise ValueError(
            f"ROI: where filter {where!r} is not a valid column-comparison "
            f"expression ({exc.msg}). Use comparisons of columns to literals "
            'combined with and/or — e.g. admin_level >= 8 and country == "ES". '
            "Column names must be plain identifiers (no spaces/backticks)."
        ) from exc
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_WHERE_NODES):
            raise ValueError(
                f"ROI: where filter {where!r} uses a disallowed construct "
                f"({type(node).__name__}). Only column/literal comparisons "
                "combined with and/or/not are allowed — function calls, "
                "attribute access, and @-variables are rejected for safety."
            )


@dataclass(frozen=True)
class FilePolygonResult:
    geometry: Any
    declared_file_crs: str | None
    source_crs: str | None
    source_crs_used: bool
    output_crs: str = "EPSG:4326"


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
    if isinstance(geom, shapely.geometry.Polygon | shapely.geometry.MultiPolygon):
        polygonal = geom
    elif isinstance(geom, BaseMultipartGeometry):
        parts = [
            part
            for part in geom.geoms
            if isinstance(
                part, shapely.geometry.Polygon | shapely.geometry.MultiPolygon
            )
        ]
        polygonal = (
            shapely.ops.unary_union(parts) if parts else shapely.geometry.Polygon()
        )
    else:  # LineString, Point, LinearRing, …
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
    """Reproject ``geom`` from ``src_crs`` to EPSG:4326 (no-op if already 4326)."""
    import pyproj

    if pyproj.CRS.from_user_input(src_crs).to_epsg() == 4326:
        return geom
    transformer = pyproj.Transformer.from_crs(src_crs, "EPSG:4326", always_xy=True)
    return shapely.ops.transform(transformer.transform, geom)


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
    """UTM CRS for ``geom``'s centroid (EPSG:326## north / 327## south)."""
    centroid = geom.centroid
    lon = max(-180.0, min(180.0, float(centroid.x)))
    # Clamp to 1..60: a centroid at exactly +180° would otherwise yield zone 61
    # (EPSG:32661 / 32761, which don't exist) and crash pyproj.
    zone = min(60, int((lon + 180.0) / 6.0) + 1)
    base = 32600 if centroid.y >= 0 else 32700
    return f"EPSG:{base + zone}"


def assert_crs_covers(crs_id: str, geom: Any) -> None:
    """Raise ``ValueError`` if ``crs_id``'s declared area-of-use does not contain
    ``geom``'s centroid.

    A metric CRS chosen for the wrong region — e.g. a far UTM zone (Turin at 7.7°E
    projected into EPSG:32628 / UTM 28N, valid ~18°W–12°W) — pushes most of the AOI
    outside the projection's domain, where pyproj returns **infinity**. Any consumer
    that projects ``geom`` into ``crs_id`` (the street network's ``target_crs``, the
    region buffer) then produces inf/NaN coordinates. Failing loudly here (with the
    correct local UTM in the message) beats silently persisting garbage geometry. A
    CRS with a global or undeclared area-of-use (e.g. EPSG:3857) always passes.
    """
    import pyproj

    aou = pyproj.CRS(crs_id).area_of_use
    if aou is None:
        return
    centroid = geom.centroid
    lon, lat = float(centroid.x), float(centroid.y)
    west, south, east, north = aou.bounds
    # area_of_use bounds can wrap the antimeridian (west > east) for a CRS centred
    # on 180° — accept lon on either side of the wrap in that case.
    if west <= east:
        in_lon = west <= lon <= east
    else:
        in_lon = lon >= west or lon <= east
    if in_lon and south <= lat <= north:
        return
    raise ValueError(
        f"metric_crs {crs_id} ({aou.name}) does not cover this region "
        f"(centroid lon={lon:.3f}°, lat={lat:.3f}°): projecting into it yields "
        f"invalid (infinite) coordinates. Use the local UTM zone "
        f"{_auto_utm_crs(geom)}, or clear metric_crs to auto-pick it."
    )


def resolve_metric_crs(geom: Any, configured: str | None) -> str:
    """The metric CRS to project ``geom`` into: ``configured`` when set, else an
    auto-picked UTM zone from the geometry's centroid.

    When ``configured`` is set, assert it actually covers ``geom`` first — a
    far/wrong zone (e.g. a region-specific CRS carried over to a distant region)
    projects coordinates to infinity, the failure mode ``assert_crs_covers``
    guards. Fail loud with the correct local zone rather than emit garbage; an
    auto-picked zone always fits. Folds the ``configured or _auto_utm_crs`` +
    conditional-assert idiom shared by ``buffer_polygon``, ``NetworkLoader``'s
    ``target_crs`` resolution, and ``OpenSpaceLoader``'s ``metric_crs``.
    """
    if configured is None:
        return _auto_utm_crs(geom)
    assert_crs_covers(configured, geom)
    return configured


def buffer_polygon(geom: Any, distance_m: float, *, crs: str | None = None) -> Any:
    """Buffer an EPSG:4326 polygon by ``distance_m`` metres; return EPSG:4326.

    The buffer is computed in a projected **metric** CRS (``crs``; auto-picked
    UTM zone from the centroid when ``None``) so the distance is true metres,
    then reprojected back to EPSG:4326. ``distance_m <= 0`` is a no-op.

    Standard edge-effect-mitigation buffer (cf. legacy ``ST_Buffer`` in the
    projected CRS, OSMnx ``buffer_dist``).
    """
    if distance_m <= 0.0:
        return geom
    import pyproj

    metric_crs = resolve_metric_crs(geom, crs)
    to_metric = pyproj.Transformer.from_crs("EPSG:4326", metric_crs, always_xy=True)
    buffered_metric = shapely.ops.transform(to_metric.transform, geom).buffer(
        distance_m
    )
    buffered = reproject_to_4326(buffered_metric, metric_crs)
    buffered = coerce_to_polygonal(buffered, context="buffered region")
    validate_lonlat_bounds(buffered, context="buffered region")
    return buffered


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

    ``source_crs`` is used ONLY when the file carries no CRS metadata (common
    for shapefiles that lost their ``.prj`` sidecar). A final lon/lat bounds
    check fails loud when the source CRS hint is wrong (e.g. a metre-coordinate
    file) instead of emitting a garbage AOI.
    """
    import geopandas as gpd

    # Validate the filter BEFORE touching the filesystem: ``query`` is an eval
    # sink, so a malformed/unsafe expression must fail loud, not read the file.
    if where is not None:
        validate_where_expression(where)

    read_kwargs: dict[str, Any] = {}
    if layer is not None:
        read_kwargs["layer"] = layer
    gdf = gpd.read_file(path, **read_kwargs)
    if where is not None:
        gdf = gdf.query(where)
        if len(gdf) == 0:
            raise ValueError(
                f"ROI: where filter {where!r} matched zero rows in {path!r}. "
                "Check the filter expression — safe column-comparison grammar."
            )
    declared_file_crs = str(gdf.crs) if gdf.crs is not None else None
    source_crs_used = gdf.crs is None
    if source_crs_used:
        # No CRS metadata: interpret coordinates in the source CRS (rather than
        # blindly as lon/lat). The bounds check below catches a wrong guess.
        gdf = gdf.set_crs(source_crs)
    if gdf.crs.to_epsg() != 4326:
        gdf = gdf.to_crs("EPSG:4326")
    polygon = coerce_to_polygonal(
        gdf.geometry.union_all(), context=f"polygon file {path!r}"
    )
    try:
        validate_lonlat_bounds(polygon, context=f"polygon from {path!r}")
    except ValueError as exc:
        raise ValueError(
            f"{exc} The file likely has no CRS metadata and is not in the "
            f"configured source CRS ({source_crs!r}); add CRS metadata to the "
            "file or set the spec's source_crs to the file's CRS."
        ) from exc
    return FilePolygonResult(
        geometry=polygon,
        declared_file_crs=declared_file_crs,
        source_crs=source_crs if source_crs_used else None,
        source_crs_used=source_crs_used,
    )


def geometry_from_wkt(wkt: str, crs: str = "EPSG:4326") -> Any:
    """Parse a WKT string to an EPSG:4326 polygon (reprojected from ``crs``)."""
    import shapely.errors
    import shapely.wkt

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
    import shapely.errors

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


__all__ = [
    "buffer_polygon",
    "coerce_to_polygonal",
    "FilePolygonResult",
    "geometry_from_geojson",
    "geometry_from_wkt",
    "read_polygon_from_file_with_provenance",
    "reproject_to_4326",
    "validate_lonlat_bounds",
    "validate_where_expression",
]
