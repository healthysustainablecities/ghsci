"""``bbox``: a spatial filter in OGC API — Features syntax.

Part 1 (OGC 17-069r4, §7.15.3): four comma-separated numbers,
``minx,miny,maxx,maxy``, in CRS84 — longitude then latitude, WGS 84. A route
that lists geometry takes it through :data:`BBoxDep` and keeps the features
that intersect the box, which is what the storage port's ``bbox`` does.

Two things the standard allows are refused, with a 400 that says so: the
six-number 3D box, since no layer has heights, and a box that crosses the
antimeridian (``minx > maxx``), since no study area does and the storage
envelope cannot wrap.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Query
from fastapi.exceptions import RequestValidationError

BBox = tuple[float, float, float, float]

_NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"

BBOX_DESCRIPTION = (
    "Only features that intersect this box: `minx,miny,maxx,maxy` in CRS84 "
    "(longitude, latitude), as OGC API — Features writes it. A box that "
    "crosses the antimeridian is refused."
)


def _refuse(message: str) -> RequestValidationError:
    return RequestValidationError(
        [{"type": "value_error", "loc": ("query", "bbox"), "msg": message}]
    )


def bbox_query(
    bbox: Annotated[
        str | None,
        Query(
            description=BBOX_DESCRIPTION,
            pattern=rf"^{_NUMBER},{_NUMBER},{_NUMBER},{_NUMBER}$",
            examples=["-15.47,28.05,-15.37,28.17"],
        ),
    ] = None,
) -> BBox | None:
    """The parsed box, or ``None`` when the request names none."""
    if bbox is None:
        return None
    minx, miny, maxx, maxy = (float(part) for part in bbox.split(","))
    if not all(-180.0 <= x <= 180.0 for x in (minx, maxx)):
        raise _refuse("longitudes must lie within [-180, 180]")
    if not all(-90.0 <= y <= 90.0 for y in (miny, maxy)):
        raise _refuse("latitudes must lie within [-90, 90]")
    if minx > maxx:
        raise _refuse("minx exceeds maxx: a box across the antimeridian")
    if miny > maxy:
        raise _refuse("miny exceeds maxy")
    return (minx, miny, maxx, maxy)


BBoxDep = Annotated[BBox | None, Depends(bbox_query)]

__all__ = ["BBOX_DESCRIPTION", "BBox", "BBoxDep", "bbox_query"]
