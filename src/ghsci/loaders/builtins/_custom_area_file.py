"""Reading and checking a file of custom areas, once, for the loader and the preview.

``check_area_file`` is the one place a file of polygons is read against the analysis
region: the run (``CustomAreasLoader.derive``) and the preview endpoint call it, so
both see the same names, clipped shapes, skipped rows and overlaps. Failures are plain
``ValueError``s worded as full sentences; the preview shows them as they are, and the
loader puts its prefix before them (``lower_first``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import shapely

from ghsci.roi._geometry import (
    NoGeometryError,
    SourceCrsBoundsError,
    WhereFilterError,
    WhereInvalidError,
    WhereMatchedNothingError,
    WhereUnknownColumnError,
    attribute_columns,
    coerce_to_polygonal,
    read_vector_features,
    resolve_metric_crs,
    where_excerpt,
)

logger = logging.getLogger(__name__)

ANALYSED_SHARE_ATTRIBUTE = "analysed_share"
"""The share of an area, as uploaded, that lies inside the analysis region."""

FILE_OVERLAPS_ATTRIBUTE = "file_overlaps"
"""On every area of a file in which some pair of areas overlaps: their colours would
stack, so the map draws outlines, and a destination or intersection counts in every area
that covers it (a file of districts and their barrios counts each barrio's edges in the
barrio). A pair overlaps when the polygonal part of its intersection, in the metric CRS,
is more than ``OVERLAP_MIN_WIDTH_M`` (10 m) wide on average, ``2 × area ÷ perimeter``:
neighbours digitised a few metres apart along a shared edge leave a strip that thin
however long the edge, so they still tile and count each point once; a nested area is
as wide as itself, whatever its size beside the file. Pairs that only touch never
overlap. Two identical areas always overlap, however thin: geometry cannot tell them
apart, so the seeded draw would depend on row order."""

OVERLAP_MIN_WIDTH_M = 10.0
"""The mean width, in metres, above which two areas overlap (``FILE_OVERLAPS_ATTRIBUTE``):
thicker than the offsets of neighbours digitised along a shared edge."""


@dataclass(frozen=True)
class KeptArea:
    """A polygon of the file that touches the region."""

    row: int
    """0-based row in the file."""
    name: str
    whole: Any
    """The polygonal part of the row, as uploaded."""
    clipped: Any
    """``whole`` clipped to the region."""
    analysed_share: float
    """``min(1, clipped.area / whole.area)``."""


SkipReason = Literal["no_polygon", "outside_region"]
"""Why a row of the file is not an area."""


@dataclass(frozen=True)
class SkippedRow:
    row: int
    reason: SkipReason
    whole: Any | None = None
    """For a row skipped as ``outside_region``, always: its polygonal part, as
    uploaded, so the preview can draw where the file lies. None for ``no_polygon``.
    The loader ignores it."""


@dataclass(frozen=True)
class CheckedAreas:
    areas: list[KeptArea]
    skipped: list[SkippedRow]
    columns: list[str]
    """The file's attribute columns (after ``where``), geometry excluded."""
    overlapping: frozenset[int]
    """Indices into ``areas`` of every area in an overlapping pair."""

    @property
    def file_overlaps(self) -> bool:
        return bool(self.overlapping)


class _LayerChoiceError(ValueError):
    """The file's layers do not say which to read: worded here, passed on as is."""


def lower_first(message: str) -> str:
    """``message`` with its first letter lower-cased, to read on after a prefix."""
    return message[:1].lower() + message[1:]


def _polygonal(geom: Any) -> Any | None:
    """``geom`` made valid and reduced to its polygons; ``None`` if it has none."""
    if geom is None or geom.is_empty:
        return None
    try:
        return coerce_to_polygonal(shapely.make_valid(geom), context="custom area")
    except ValueError:
        return None


def overlapping_areas(
    shapes: list[Any], region: Any, metric_crs: str | None
) -> frozenset[int]:
    """Indices of ``shapes`` that overlap another (``FILE_OVERLAPS_ATTRIBUTE``): a pair
    of identical shapes (``shapely.equals``) always does, since geometry cannot tell
    them apart and the seeded draw would depend on row order; otherwise the polygonal
    part of their intersection, projected to the metric CRS, has an area and
    a mean width ``2 × area ÷ perimeter`` (holes included) above ``OVERLAP_MIN_WIDTH_M``.
    The lines and points where a pair touches are left out, of the perimeter too.

    Every candidate pair from the tree is tested at once: equal, then intersected,
    then the polygonal parts projected and measured together."""
    from ghsci.spatial.geo import reproject_many

    if len(shapes) < 2:
        return frozenset()
    geometries = np.empty(len(shapes), dtype=object)
    geometries[:] = shapes
    first, second = shapely.STRtree(geometries).query(
        geometries, predicate="intersects"
    )
    pair = first < second
    first, second = first[pair], second[pair]
    same = shapely.equals(geometries[first], geometries[second])
    found = {int(i) for i in (*first[same], *second[same])}
    first, second = first[~same], second[~same]
    # the polygonal part of each intersection: its (Multi)Polygons, one level down
    parts, owner = shapely.get_parts(
        shapely.intersection(geometries[first], geometries[second]),
        return_index=True,
    )
    polygonal = np.isin(shapely.get_type_id(parts), _POLYGONAL_TYPE_IDS)
    polygons, index = shapely.get_parts(parts[polygonal], return_index=True)
    if not len(polygons):
        return frozenset(found)
    owner = owner[polygonal][index]
    pairs = np.unique(owner)
    overlaps = reproject_many(
        shapely.multipolygons(polygons, indices=np.searchsorted(pairs, owner)),
        src_crs="EPSG:4326",
        dst_crs=resolve_metric_crs(region, metric_crs),
    )
    area = shapely.area(overlaps)
    with np.errstate(divide="ignore", invalid="ignore"):  # no area: not wide
        wide = (area > 0) & (2 * area / shapely.length(overlaps) > OVERLAP_MIN_WIDTH_M)
    found.update(int(i) for i in first[pairs[wide]])
    found.update(int(j) for j in second[pairs[wide]])
    return frozenset(found)


_POLYGONAL_TYPE_IDS = (
    shapely.GeometryType.POLYGON,
    shapely.GeometryType.MULTIPOLYGON,
)


AREA_FILE_RULES_VERSION = 9
"""The version of the rules ``check_area_file`` applies, in the preview's cache key:
bump it with any change to what a file's check returns, so no preview keeps an old
answer."""


def _area_name(value: Any, row: int) -> str:
    """The area's name: the cell as text, or ``Area N`` when it is missing or blank.

    A whole real number (a Python or numpy float) prints as an integer: pyogrio reads an integer column that has a
    null as float64, so a code would otherwise come out as ``28079.0``."""
    import numpy as np
    import pandas as pd

    if value is None or pd.isna(value):
        return f"Area {row + 1}"
    if isinstance(value, float | np.floating) and float(value).is_integer():
        text = str(int(value))
    else:
        text = str(value)
    return text if text.strip() else f"Area {row + 1}"


def check_area_file(
    path: str,
    *,
    region: Any,
    name_column: str | None,
    layer: str | None,
    where: str | None,
    source_crs: str,
    metric_crs: str | None,
) -> CheckedAreas:
    """Read ``path`` and check each row against ``region``.

    Raises ``ValueError`` for a file that cannot be read, an invalid ``source_crs``, a
    file with several layers and none chosen, a file or layer with no shapes, a
    ``where`` filter that is unsafe, cannot be evaluated or matches no row, an unknown
    ``name_column``, no polygon at all, or no polygon touching the region. Any other
    failure to read the file is worded as one it could not read, and logged."""
    import pyproj
    from pyogrio.errors import DataLayerError, DataSourceError

    try:
        pyproj.CRS.from_user_input(source_crs)
    except pyproj.exceptions.CRSError as exc:
        raise ValueError(
            f"The coordinate system {source_crs!r} is not one that is known. Under "
            "Advanced (Coordinate system), give the file's own as a code such as "
            "EPSG:25830, or clear it."
        ) from exc

    # Only the where errors below quote the filter, and they arise only when it is set.
    quoted_where = where_excerpt(where) if where is not None else "''"

    def require_layer(layers: list[str]) -> None:
        if layer is not None and layer not in layers:
            raise _LayerChoiceError(
                f"The file has no layer {layer!r}. It has: "
                f"{', '.join(layers) or 'none'}."
            )
        if not layers:
            raise _LayerChoiceError("The file has no layers. Upload a file of areas.")
        if layer is None and len(layers) > 1:
            raise _LayerChoiceError(
                f"The file has {len(layers)} layers ({', '.join(layers)}), so which "
                "one to read is not known. Upload a file with one layer, or choose "
                "the layer under Advanced."
            )

    try:
        features = read_vector_features(
            path,
            layer=layer,
            where=where,
            source_crs=source_crs,
            check_layers=require_layer,
        )
    except (DataSourceError, DataLayerError, pyproj.exceptions.CRSError) as exc:
        raise ValueError(
            f"The file cannot be read as a file of areas ({exc}). Upload a "
            "GeoPackage, GeoJSON or FlatGeobuf file of polygons."
        ) from exc
    except WhereInvalidError as exc:
        raise ValueError(
            f"The where filter {quoted_where} cannot be used ({exc.reason}). Compare "
            "columns with values, combined with and/or, such as type == 'district', "
            "or clear the filter."
        ) from exc
    except WhereUnknownColumnError as exc:
        raise ValueError(
            f"The where filter {quoted_where} uses a column the file does not have. "
            f"It has: {', '.join(exc.columns)}."
        ) from exc
    except WhereFilterError as exc:
        if exc.too_long:
            raise ValueError(
                f"The where filter {quoted_where} is too long to evaluate. Shorten it, "
                "for example with in ['a', 'b'] in place of a chain of or, or "
                "clear the filter."
            ) from exc
        if exc.not_a_condition:
            part = (
                f" (`{where_excerpt(exc.operand, quoted=False)}` is not one)"
                if exc.operand
                else ""
            )
            example = (
                f"`{exc.number_column} == 1` (a true/false column with blanks reads "
                "as numbers)"
                if exc.number_column
                else "kind == 'district'"
            )
            raise ValueError(
                f"The where filter {quoted_where} is not a true/false "
                f"condition{part}. Compare a column with a value, such as {example}, "
                "or clear the filter."
            ) from exc
        raise ValueError(
            f"The where filter {quoted_where} compares a column with a value of another "
            f"type ({exc.reason}). Compare numbers with numbers and text with quoted "
            "text, or clear the filter."
        ) from exc
    except WhereMatchedNothingError as exc:
        raise ValueError(
            f"The where filter {quoted_where} matches no rows of the file. Check the "
            "filter, or clear it."
        ) from exc
    except SourceCrsBoundsError as exc:
        x0, y0, x1, y1 = exc.bounds
        if not exc.source_crs_used:
            raise ValueError(
                f"The areas lie at ({x0:.1f}, {y0:.1f}) to ({x1:.1f}, {y1:.1f}) "
                f"in the file's own coordinate system, {exc.declared_file_crs}, "
                "which is not a position on Earth. The file states "
                f"{exc.declared_file_crs} but its coordinates are not in it: fix "
                "the file's coordinate system."
            ) from exc
        raise ValueError(
            f"The areas lie at ({x0:.1f}, {y0:.1f}) to ({x1:.1f}, {y1:.1f}) when "
            f"read in {exc.source_crs}, which is not a position on Earth. The file "
            "states no coordinate system: choose its own under Advanced "
            "(Coordinate system)."
        ) from exc
    except NoGeometryError as exc:
        if exc.layer is not None and layer is not None:
            raise ValueError(
                f"The layer {exc.layer!r} has no shapes: it is a table of attributes "
                "only. Choose the layer of areas under Advanced."
            ) from exc
        raise ValueError(
            "The file has no shapes: it is a table of attributes only. Upload a "
            "GeoPackage, GeoJSON or FlatGeobuf file of polygons."
        ) from exc
    except _LayerChoiceError:
        raise
    except Exception as exc:
        # Opening and reading the user's file can fail in ways the handlers above
        # do not know (a GDAL driver, pandas, geopandas): word it, keep the cause.
        logger.warning("reading the custom areas file %r failed", path, exc_info=True)
        raise ValueError(
            f"The file could not be read: {str(exc) or type(exc).__name__}"
        ) from exc
    frame = features.frame
    columns = list(attribute_columns(frame))
    if name_column is not None and name_column not in columns:
        raise ValueError(
            f"The file has no column {name_column!r}. It has: {', '.join(columns)}."
        )
    names = frame[name_column] if name_column is not None else [None] * len(frame)

    wholes: list[tuple[int, str, Any | None]] = []
    for label, name, geometry in zip(frame.index, names, frame.geometry, strict=True):
        row = int(label)
        wholes.append(
            (
                row,
                _area_name(name, row),
                _polygonal(geometry),
            )
        )
    if not any(shape is not None for *_, shape in wholes):
        raise ValueError(
            "The file has no polygons. Upload a file of areas, not points or lines."
        )

    # one prepared test for every shape: a shape inside the region is its own clip
    shapely.prepare(region)
    inside = iter(
        shapely.contains(
            region, [shape for *_, shape in wholes if shape is not None]
        ).tolist()
    )
    areas: list[KeptArea] = []
    skipped: list[SkippedRow] = []
    for row, name, shape in wholes:
        if shape is None:
            skipped.append(SkippedRow(row, "no_polygon"))
            continue
        if next(inside):
            areas.append(KeptArea(row, name, shape, shape, 1.0))
            continue
        clipped = _polygonal(shapely.intersection(shape, region))
        if clipped is None:
            skipped.append(SkippedRow(row, "outside_region", whole=shape))
            continue
        areas.append(
            KeptArea(
                row=row,
                name=name,
                whole=shape,
                clipped=clipped,
                analysed_share=min(1.0, clipped.area / shape.area),
            )
        )
    if not areas:
        raise ValueError(
            "No area touches the study region. Check that the file covers this city "
            "and states its coordinate system correctly."
        )
    return CheckedAreas(
        areas=areas,
        skipped=skipped,
        columns=columns,
        overlapping=overlapping_areas([a.clipped for a in areas], region, metric_crs),
    )


__all__ = [
    "ANALYSED_SHARE_ATTRIBUTE",
    "AREA_FILE_RULES_VERSION",
    "FILE_OVERLAPS_ATTRIBUTE",
    "OVERLAP_MIN_WIDTH_M",
    "CheckedAreas",
    "KeptArea",
    "SkipReason",
    "SkippedRow",
    "check_area_file",
    "lower_first",
    "overlapping_areas",
]
