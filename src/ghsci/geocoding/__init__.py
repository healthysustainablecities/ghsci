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


class GeocodeCandidate(BaseModel):
    """One areal boundary candidate from a ranked place search.

    A search candidate is for *disambiguation only*: ``geojson_geometry`` is
    the simplified polygon the search asked for (``polygon_threshold``), never
    the study area. The caller picks one and re-resolves it by its
    ``osm_type`` + ``osm_id`` pin, which returns the full-precision boundary.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    display_name: str
    osm_type: str | None = None
    osm_id: int | None = None
    country_code: str | None = None
    place_type: str | None = None
    """Nominatim's ``addresstype`` (falling back to ``type``) — the badge a
    picker shows to tell a municipality from the province of the same name."""
    bbox: tuple[float, float, float, float] | None = None
    geojson_geometry: dict[str, Any]


class AddressPoint(BaseModel):
    """One geocoded street address. Never stored, cached or logged."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    lon: float
    lat: float


class GeocodeSearchResult(BaseModel):
    """Areal candidates, plus how many ranked results were dropped.

    ``filtered_out`` is what lets a caller distinguish "nothing matched" from
    "things matched but none is a boundary" — the second wants a different
    message ("add a country or a district"), and without the count it reads as
    the first. Zero candidates is a RESULT, not an error: unlike
    :meth:`GeocodingService.geocode`, a search that finds nothing returns an
    empty tuple rather than raising ``GeocodingNotFound``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidates: tuple[GeocodeCandidate, ...] = ()
    filtered_out: int = 0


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

    def search(
        self,
        query: str,
        *,
        country_code: str | None = None,
        limit: int | None = None,
    ) -> GeocodeSearchResult:
        """Ranked areal candidates for a free-text place query.

        Separate from :meth:`geocode` because the two answer different
        questions: ``geocode`` resolves ONE authoritative boundary, this offers
        a choice. Adapters must not spend the authoritative request budget here
        — a picker calls it per keystroke.
        """
        ...

    def reverse_country_code(self, lon: float, lat: float) -> str | None: ...

    def locate_address(
        self, query: str, *, viewbox: tuple[float, float, float, float]
    ) -> AddressPoint | None:
        """The one best match for a street address inside ``viewbox`` (west,
        south, east, north), or ``None``. Never cached, never logged: a person's
        address is not ours to keep."""
        ...


__all__ = [
    "AddressPoint",
    "GeocodeCandidate",
    "GeocodeResult",
    "GeocodeSearchResult",
    "GeocodingError",
    "GeocodingNotFound",
    "GeocodingService",
    "GeocodingUnavailable",
]
