"""Whether a storage engine reads a projection as pyproj does.

Sample points are stored in the run's metric CRS, computed with pyproj. The maps and
downloads take them back to longitude and latitude with the engine's own PROJ, which
may not know the projection, or may read it differently. Each adapter asks its engine
where one point of a batch is, before writing it, and the answer is checked here."""

from __future__ import annotations

import math
from typing import Any

from ghsci.storage.errors import UnresolvableConfigError

ENGINE_AGREEMENT_M = 0.01


class StorageCrsMismatchError(UnresolvableConfigError):
    """The storage engine cannot place sample points stored in the run's metric CRS."""

    status = 400

    def __init__(self, message: str) -> None:
        # The subtype the run-failure screen opens Map projection for.
        super().__init__(message, context={"error_code": "metric_crs_not_stored"})


def first_sample_point(batch: Any) -> tuple[float, float] | None:
    """The first sample point of a curated batch of either form, as stored."""
    import shapely

    features = batch.features
    wkb: Any
    if isinstance(features, list):
        wkb = next(
            (f.geometry_wkb_hex for f in features if f.type_slug == "sample_point"),
            None,
        )
    else:
        found = features.type_slug == "sample_point" and len(features)
        wkb = features.geometry_wkb[0] if found else None
    if wkb is None:
        return None
    point = shapely.from_wkb(wkb)
    return float(point.x), float(point.y)


def require_engine_agreement(
    crs: str,
    xy: tuple[float, float],
    engine_lonlat: tuple[float, float] | None,
) -> None:
    """Raise unless the engine put ``xy`` within ``ENGINE_AGREEMENT_M`` of where pyproj
    does. ``engine_lonlat`` is ``None`` when the engine cannot read ``crs``. Points
    stored in EPSG:4326 (a project with no network) are never converted."""
    if crs == "EPSG:4326":
        return
    from pyproj import Geod, Transformer

    # ponytail: refused only once the network is built; check in the region preview
    # too if such a projection is ever reported.
    distance = math.inf
    if engine_lonlat is not None:
        lonlat = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform(*xy)
        distance = Geod(ellps="WGS84").inv(*lonlat, *engine_lonlat)[2]
    if distance <= ENGINE_AGREEMENT_M:
        return
    problem = (
        f"places a sample point {distance:.2f} m from its position"
        if math.isfinite(distance)
        else "cannot read it"
    )
    raise StorageCrsMismatchError(
        f"metric_crs {crs} cannot be used for maps and downloads: the project "
        f"database {problem}. Choose the local UTM zone."
    )


__all__ = [
    "ENGINE_AGREEMENT_M",
    "StorageCrsMismatchError",
    "first_sample_point",
    "require_engine_agreement",
]
