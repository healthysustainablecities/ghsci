"""Geocoding port — resolve a place-name string to a boundary polygon.

``RegionLoader``'s ``kind="place"`` mode needs to turn a free-text place
name (e.g. ``"Las Palmas de Gran Canaria, Spain"``) into an administrative-
boundary **polygon**. That is the one region-acquisition strategy that
touches the network, so it sits behind a narrow port — the
``GeocodingService`` protocol — with one real adapter (``NominatimGeocoder``,
in ``nominatim.py``) and a fake injected in tests. This keeps the loader
offline-testable (Tiers 1-3) and lets the backend be swapped (a self-hosted
Nominatim, or a future offline gazetteer) without touching ``RegionLoader``.

Design rationale lives in
``docs/architecture/specs/loaders/region.md`` §9.
"""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict


class GeocodingError(Exception):
    """Base class for all geocoding failures."""


class GeocodingNotFound(GeocodingError):
    """No areal (Polygon/MultiPolygon) boundary matched the query.

    Raised when the geocoder returns zero results, when none of the
    results carry an areal geometry (a place name that resolves only to a
    point/line is not a region), or when an explicit ``which_result`` index
    points at a non-areal / out-of-range result. The message lists the
    candidate display names so the caller can refine the query.
    """


class GeocodingUnavailable(GeocodingError):
    """The geocoding service could not be reached or kept failing.

    Raised after retries are exhausted on transport errors / ``429`` /
    ``5xx`` responses. Distinct from ``GeocodingNotFound`` (a definitive
    "no such place") so callers can treat a transient outage differently
    from a bad query.
    """


class GeocodeResult(BaseModel):
    """A resolved boundary polygon for a place name.

    ``geojson_geometry`` is a GeoJSON geometry mapping (``Polygon`` or
    ``MultiPolygon``) in EPSG:4326 — the CRS Nominatim returns and the v1
    canonical CRS, so no reprojection is needed. ``raw_bytes`` is the
    verbatim service response, cached by the loader in the content-addressed
    Raw zone for audit + ToS-mandated result caching.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    geojson_geometry: dict[str, Any]
    crs: str = "EPSG:4326"
    display_name: str
    osm_type: str | None = None
    osm_id: int | None = None
    country_code: str | None = None
    raw_bytes: bytes


class GeocodingService(Protocol):
    """Narrow port: place name (+ optional disambiguators) → polygon.

    A pinned ``osm_type`` + ``osm_id`` (logged on the first resolve) makes
    re-resolution deterministic regardless of ranking drift — adapters that
    support it should do a direct lookup instead of a ranked search.
    """

    def geocode(
        self,
        query: str,
        *,
        country_code: str | None = None,
        which_result: int | None = None,
        osm_type: str | None = None,
        osm_id: int | None = None,
    ) -> GeocodeResult: ...

    def reverse_country_code(self, lon: float, lat: float) -> str | None: ...


__all__ = [
    "GeocodeResult",
    "GeocodingError",
    "GeocodingNotFound",
    "GeocodingService",
    "GeocodingUnavailable",
]
