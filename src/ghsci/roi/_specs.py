"""Region-of-Interest source specifications.

Pure Pydantic models with **no geometry/network dependencies**, so importing
them (e.g. from ``ghsci.settings`` for the shared validator) stays cheap. The
geometry work lives in ``ghsci.roi._geometry`` and is loaded lazily by
``resolve_roi``.

Each spec is one way to define a Region of Interest:

- ``BoundsSpec`` — a bounding box (in ``crs``, default EPSG:4326).
- ``FileSpec`` — a polygon read from a vector file (geopandas);
  ``source_crs`` is the CRS used when the file carries no CRS metadata.
- ``PlaceSpec`` — a place name geocoded to an administrative boundary.
- ``WKTSpec`` — a WKT geometry string (in ``crs``).
- ``GeoJSONSpec`` — a GeoJSON geometry / Feature / FeatureCollection (EPSG:4326
  by RFC 7946).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator


def require_osm_pin_pair(osm_type: object, osm_id: object) -> None:
    """Raise ``ValueError`` unless ``osm_type`` and ``osm_id`` are both set or
    both ``None`` — the single home for the OSM-pin "both-or-neither" rule
    (used by :class:`PlaceSpec` and ``settings.region.RegionFromPlace``)."""
    if (osm_type is None) != (osm_id is None):
        raise ValueError("osm pinning requires BOTH osm_type and osm_id (or neither).")


def require_valid_lonlat_bbox(bbox: tuple[float, float, float, float]) -> None:
    """Raise ``ValueError`` unless ``bbox`` is an ordered EPSG:4326
    ``(lon_min, lat_min, lon_max, lat_max)`` within valid lon/lat ranges — the
    single home for the bbox-validity rule (used by ``RegionLoaderParams`` and
    ``settings.region.RegionFromBounds``, both of which pin EPSG:4326)."""
    lon_min, lat_min, lon_max, lat_max = bbox
    if not (lon_min < lon_max and lat_min < lat_max):
        raise ValueError(
            "bbox must be (lon_min, lat_min, lon_max, lat_max) with "
            "lon_min < lon_max and lat_min < lat_max"
        )
    if not (-180.0 <= lon_min and lon_max <= 180.0):
        raise ValueError(
            f"bbox longitudes must be within [-180, 180]; "
            f"got lon_min={lon_min}, lon_max={lon_max}."
        )
    if not (-90.0 <= lat_min and lat_max <= 90.0):
        raise ValueError(
            f"bbox latitudes must be within [-90, 90]; "
            f"got lat_min={lat_min}, lat_max={lat_max}."
        )


class _Base(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BoundsSpec(_Base):
    bbox: tuple[float, float, float, float]
    crs: str = "EPSG:4326"


class FileSpec(_Base):
    path: str
    layer: str | None = None
    where: str | None = None
    source_crs: str = "EPSG:4326"
    """CRS used when the file has no CRS metadata; a file that declares its
    own CRS ignores this."""


class PlaceSpec(_Base):
    query: str
    country_code: str | None = None
    which_result: int | None = None
    osm_type: str | None = None
    osm_id: int | None = None

    @model_validator(mode="after")
    def _check_osm_pin(self) -> PlaceSpec:
        require_osm_pin_pair(self.osm_type, self.osm_id)
        return self


class WKTSpec(_Base):
    wkt: str
    crs: str = "EPSG:4326"


class GeoJSONSpec(_Base):
    geojson: dict[str, Any]
    """A GeoJSON geometry, Feature, or FeatureCollection (EPSG:4326)."""


__all__ = [
    "BoundsSpec",
    "FileSpec",
    "GeoJSONSpec",
    "PlaceSpec",
    "WKTSpec",
    "require_osm_pin_pair",
    "require_valid_lonlat_bbox",
]
