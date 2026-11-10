"""Shared spatial primitives of the indicator kernels, one copy of each.

The network's metric CRS, the analysis region in that CRS, grid-cell polygons,
counting points in polygons, the area of a cell or a region, and a methodology
field read off an indicator context. Every family module that needs one of these
imports it from here, so a rule (which predicate, which area) is written once.

This is shared core (an underscore builtin): an edit recomputes every indicator
(``_input_fingerprint._shared_core_files``), so it holds only small, stable
primitives, not formulas that change with a family.
"""

from __future__ import annotations

from typing import Any, Literal

import numpy as np
import shapely
import shapely.wkb

from ghsci.indicators.builtins._accessibility_config import _CURATED_CRS
from ghsci.roi._geometry import geodesic_area_km2
from ghsci.spatial.geo import reproject, reproject_many
from ghsci.spatial.network_io import require_target_crs

#: How a point is matched to an area (OGC DE-9IM). A point exactly on the area's
#: edge: ``contains`` leaves it out, ``covers`` and ``intersects`` count it, so on
#: a tessellation ``contains`` drops a point on a shared edge and ``intersects``
#: counts it in both cells. Each count states its rule; the legacy tool's are kept.
Predicate = Literal["contains", "covers", "intersects"]

#: Stamped on the analysis region by the region loader under ``planar_area``.
PLANAR_AREA_ATTRIBUTE = "planar_area_km2"
PLANAR_AREA_CRS_ATTRIBUTE = "planar_area_crs"
GEODESIC_AREA_METHOD = "geodesic_area_via_pyproj_Geod_WGS84"


def methodology_field(ctx: Any, field: str, default: Any) -> Any:
    """The methodology's ``field``, or ``default`` when the context carries no
    methodology (kernels called directly in tests)."""
    return getattr(getattr(ctx, "methodology", None), field, default)


def network_sentinel(inputs: dict[str, Any]) -> Any | None:
    """The project's ``network`` sentinel feature among ``inputs["network"]``."""
    return next((f for f in inputs["network"] if f.type_slug == "network"), None)


def network_crs(inputs: dict[str, Any]) -> str | None:
    """The network's metric CRS, read off its sentinel (no graph load), or ``None``
    without a network. Every count and area test in a kernel runs in this CRS."""
    sentinel = network_sentinel(inputs)
    return None if sentinel is None else require_target_crs(sentinel.attributes_json)


def analysis_region_geometry(region_rows: Any) -> Any | None:
    """The analysis region's geometry from ``region`` rows of any projection, or
    ``None`` without one. The region loader writes the analysis region and its
    buffered acquisition twin, which it marks ``buffered_from``; full rows also carry
    ``source_record_ref`` (``loaders.builtins.region.analysis_region``), the
    ``spatial`` projection does not. The union is kept as the grid origins were
    always derived from it, so they stay bit for bit."""
    geometries = shapely.from_wkb(
        [
            bytes.fromhex(feature.geometry_wkb_hex)
            for feature in region_rows
            if feature.type_slug == "region"
            and not (feature.attributes_json or {}).get("buffered_from")
        ]
    )
    return shapely.union_all(geometries) if len(geometries) else None


def region_polygon(region_feat: Any) -> Any:
    """A region feature's polygon, in the canonical EPSG:4326."""
    return shapely.wkb.loads(bytes.fromhex(region_feat.geometry_wkb_hex))


def region_in(region_feat: Any, crs: str) -> Any:
    """A region feature's polygon reprojected into ``crs`` and prepared, ready for
    the vectorised point tests."""
    polygon = reproject(region_polygon(region_feat), src_crs=_CURATED_CRS, dst_crs=crs)
    shapely.prepare(polygon)
    return polygon


def lattice_cell_bounds(ctx: Any) -> bool:
    """Whether the methodology asks for each cell's own lattice box
    (``cell_bounds="lattice"``), the ``exact_bounds`` of :func:`cell_polygons`."""
    return bool(methodology_field(ctx, "cell_bounds", "footprint") == "lattice")


def cell_polygons(
    cells: list[Any], *, grid_cells_crs: str, network_crs: str, exact_bounds: bool
) -> Any:
    """The cells as polygons in the network's CRS.

    By default the stored footprints reprojected from EPSG:4326, whose round trip moves
    an edge by about a millimetre in some projections. With ``exact_bounds`` (the
    methodology's ``cell_bounds="lattice"``) the cell's own box, stamped by the grid
    loader in the CRS the grid was built in, when every cell has one in the network's CRS:
    legacy's polygon bit for bit, so a node or an intersection a millimetre from an edge
    lands where legacy's ``ST_Intersects`` and ``ST_Contains`` put it. Otherwise the
    footprints, as before."""
    if exact_bounds:
        from ghsci.spatial.cell_bounds import exact_cell_polygons

        exact = exact_cell_polygons(
            [getattr(feat, "attributes_json", None) for feat in cells], network_crs
        )
        if exact is not None:
            return exact
    return reproject_many(
        shapely.from_wkb([feat.geometry_wkb_hex for feat in cells]),
        src_crs=grid_cells_crs,
        dst_crs=network_crs,
    )


def points_per_polygon(
    points: Any, polygons: Any, *, predicate: Literal["contains", "intersects"]
) -> Any:
    """How many of ``points`` (an ``(n, 2)`` array) each polygon holds, as an int
    array, by the spatial ``predicate`` (``"contains"``: boundary-exclusive, as
    PostGIS ``ST_Contains``; ``"intersects"``: boundary-inclusive, ``ST_Intersects``)."""
    from shapely.strtree import STRtree

    tree = STRtree(np.asarray(shapely.points(np.asarray(points).reshape(-1, 2))))
    return np.bincount(
        tree.query(polygons, predicate=predicate)[0], minlength=len(polygons)
    )


#: Keys the boundary draw (ADR 0021): fixed, so a re-run gives the same counts.
_TIE_SEED = b"ghsci/adr-0021/point-tie"


def one_owner(points_xy: Any, polygons: Any) -> Any:
    """For each point of ``points_xy`` (``(n, 2)``), the index of the polygon that owns
    it, or ``-1`` when none ``covers`` it. A point on a shared edge is owned once,
    never by every polygon it touches (ADR 0021): the covering polygons are ordered
    by their geometry (a hash of their WKB, never an id or the input order) and one is
    drawn with a fixed-seed hash of the point's coordinates. The one tie-break;
    :func:`point_owners` reuses it."""
    from hashlib import blake2b

    from shapely.strtree import STRtree

    xy = np.asarray(points_xy, dtype="<f8").reshape(-1, 2)
    points = np.asarray(shapely.points(xy))
    owner = np.full(len(points), -1, dtype=np.intp)
    if not len(points) or not len(polygons):
        return owner
    polygon_at, point_at = STRtree(points).query(polygons, predicate="covers")
    by_point = np.argsort(point_at, kind="stable")
    polygon_at, point_at = polygon_at[by_point], point_at[by_point]
    starts = np.flatnonzero(np.r_[True, point_at[1:] != point_at[:-1]])
    stops = np.r_[starts[1:], len(point_at)]
    keys: dict[int, tuple[bytes, bytes]] = {}
    for start, stop in zip(starts, stops, strict=True):
        point = int(point_at[start])
        if stop - start == 1:
            owner[point] = polygon_at[start]
            continue
        candidates = [int(i) for i in polygon_at[start:stop]]
        for i in candidates:
            if i not in keys:
                wkb = shapely.to_wkb(polygons[i])
                keys[i] = (blake2b(wkb, digest_size=8).digest(), wkb)
        candidates.sort(key=keys.__getitem__)
        draw = blake2b(
            np.asarray([xy[point, 0] + 0.0, xy[point, 1] + 0.0], "<f8").tobytes(),
            key=_TIE_SEED,
            digest_size=8,
        ).digest()
        owner[point] = candidates[int.from_bytes(draw, "little") % len(candidates)]
    return owner


def point_owners(points_xy: Any, polygons: Any) -> Any:
    """``(point index, polygon index)`` pairs for polygons that may overlap: a point
    belongs to every polygon whose interior holds it, and one lying only on boundaries
    goes to the polygon :func:`one_owner` draws, so a point on a shared edge counts
    once and a point inside two overlapping areas counts in both."""
    from shapely.strtree import STRtree

    points = np.asarray(shapely.points(np.asarray(points_xy).reshape(-1, 2)))
    if not len(points) or not len(polygons):
        return np.empty((0, 2), dtype=np.intp)
    polygon_at, point_at = STRtree(points).query(polygons, predicate="contains")
    owner = one_owner(points_xy, polygons)
    edge = np.flatnonzero((owner >= 0) & ~np.isin(np.arange(len(points)), point_at))
    pairs = np.concatenate(
        [
            np.column_stack([point_at, polygon_at]),
            np.column_stack([edge, owner[edge]]),
        ]
    ).astype(np.intp)
    return pairs[np.lexsort((pairs[:, 1], pairs[:, 0]))]


def cell_intersection_counts(points: Any, polygons: Any) -> Any:
    """Intersection POINTS in each polygon, as an int array: legacy ``ST_Contains``
    (boundary-exclusive, so a centroid on a shared edge is in neither cell and is
    not double-counted), not nodes flagged by snapping. Shared by the
    neighbourhood densities and the per-cell intersection counts."""
    return points_per_polygon(points, polygons, predicate="contains")


def count_in_polygon(polygon: Any, x: Any, y: Any, *, predicate: Predicate) -> int:
    """How many of the points ``(x, y)`` the (prepared) ``polygon`` holds."""
    if predicate == "contains":
        inside = shapely.contains_xy(polygon, x, y)
    elif predicate == "intersects":
        inside = shapely.intersects_xy(polygon, x, y)
    elif predicate == "covers":
        inside = shapely.covers(polygon, shapely.points(x, y))
    else:
        raise ValueError(f"unknown predicate {predicate!r}")
    return int(np.count_nonzero(inside))


def _stamped_or_geodesic_km2(
    feature: Any, key: str, polygon: Any = None, *, use_stamped: bool = True
) -> tuple[float, bool]:
    """``(area in km², whether it is the stamped value)``: the area a loader stamped
    on the feature under ``key`` when ``use_stamped`` and it is there, else the
    geodesic area of its polygon (``pyproj.Geod`` over the WGS84 footprint)."""
    stamped = (feature.attributes_json or {}).get(key)
    if use_stamped and stamped is not None:
        return float(stamped), True
    if polygon is None:
        polygon = region_polygon(feature)
    return geodesic_area_km2(polygon), False


def cell_area_km2(cell: Any) -> float:
    """A grid cell's area in km². ``RasterGridLoader`` stashes ``area_km2`` on
    ``attributes_json`` at emit time (planar in the grid's CRS under a methodology
    whose ``cell_area`` asks, geodesic otherwise), so the kernel reads the cached
    value instead of paying a per-row ``Geod.geometry_area_perimeter`` call. Cells
    written by older loader versions (no cached area) fall back to the geodesic
    computation for parity."""
    return _stamped_or_geodesic_km2(cell, "area_km2")[0]


def region_area_km2(
    region_feat: Any, polygon: Any, region_area: str = "geodesic"
) -> tuple[float, dict[str, str]]:
    """``(area in km², the lineage that says how it was measured)`` of a region.

    ``"planar"`` reads the area the region loader stamped in the metric CRS
    (``planar_area_km2``, legacy's ``ST_Area(geom) / 10^6``); a region without one (stored
    before the methodology asked) is measured on the ellipsoid, and the lineage says so."""
    area, stamped = _stamped_or_geodesic_km2(
        region_feat, PLANAR_AREA_ATTRIBUTE, polygon, use_stamped=region_area == "planar"
    )
    if stamped:
        crs = (region_feat.attributes_json or {}).get(PLANAR_AREA_CRS_ATTRIBUTE)
        return area, {"method": "planar_area_in_metric_crs", "area_crs": str(crs)}
    return area, {"method": GEODESIC_AREA_METHOD}


__all__ = [
    "GEODESIC_AREA_METHOD",
    "analysis_region_geometry",
    "PLANAR_AREA_ATTRIBUTE",
    "PLANAR_AREA_CRS_ATTRIBUTE",
    "Predicate",
    "cell_area_km2",
    "cell_intersection_counts",
    "cell_polygons",
    "count_in_polygon",
    "lattice_cell_bounds",
    "network_crs",
    "network_sentinel",
    "one_owner",
    "point_owners",
    "points_per_polygon",
    "methodology_field",
    "region_area_km2",
    "region_in",
    "region_polygon",
]
