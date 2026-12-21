"""Test double for the ``GeocodingService`` port.

``RegionLoader``'s ``kind="place"`` mode resolves a place name to a polygon
through the ``GeocodingService`` port. Tests inject this fake (by
monkeypatching ``ghsci.loaders.builtins.region._make_geocoder``) so the place
mode is exercised offline, with no network and no real Nominatim call.
"""

from __future__ import annotations

import json
from typing import Any

from ghsci.geocoding import (
    AddressPoint,
    GeocodeCandidate,
    GeocodeResult,
    GeocodeSearchResult,
)


def make_geocode_result(
    *,
    geojson_geometry: dict[str, Any] | None = None,
    display_name: str = "Test Place",
    osm_type: str | None = "relation",
    osm_id: int | None = 123,
    country_code: str | None = None,
) -> GeocodeResult:
    """Build a ``GeocodeResult`` with a default unit-square polygon.

    ``raw_bytes`` is a minimal JSON-serialised stand-in for a Nominatim
    response so the loader's Raw-zone caching path has bytes to write.
    """
    geometry = geojson_geometry or {
        "type": "Polygon",
        "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]],
    }
    raw = json.dumps(
        [
            {
                "display_name": display_name,
                "osm_type": osm_type,
                "osm_id": osm_id,
                "address": (
                    {"country_code": country_code.lower()}
                    if country_code is not None
                    else None
                ),
                "geojson": geometry,
            }
        ]
    ).encode("utf-8")
    return GeocodeResult(
        geojson_geometry=geometry,
        display_name=display_name,
        osm_type=osm_type,
        osm_id=osm_id,
        country_code=country_code,
        raw_bytes=raw,
    )


class FakeGeocodingService:
    """In-memory ``GeocodingService``: returns a canned result or raises.

    Records every call in ``calls`` so tests can assert the loader forwarded
    the query and disambiguators. Pass ``error`` to simulate a geocoding
    failure (``GeocodingNotFound`` / ``GeocodingUnavailable``).
    """

    def __init__(
        self,
        result: GeocodeResult | None = None,
        *,
        reverse_country_code: str | None = None,
        error: Exception | None = None,
        search_result: GeocodeSearchResult | None = None,
        address_point: AddressPoint | None = None,
    ) -> None:
        self._address_point = address_point
        self._result = result if result is not None else make_geocode_result()
        self._search_result = search_result
        self._reverse_country_code = reverse_country_code
        self._error = error
        self.calls: list[dict[str, Any]] = []

    def geocode(
        self,
        query: str,
        *,
        country_code: str | None = None,
        which_result: int | None = None,
        osm_type: str | None = None,
        osm_id: int | None = None,
    ) -> GeocodeResult:
        self.calls.append(
            {
                "query": query,
                "country_code": country_code,
                "which_result": which_result,
                "osm_type": osm_type,
                "osm_id": osm_id,
            }
        )
        if self._error is not None:
            raise self._error
        return self._result

    def search(
        self,
        query: str,
        *,
        country_code: str | None = None,
        limit: int | None = None,
    ) -> GeocodeSearchResult:
        self.calls.append(
            {"search_query": query, "country_code": country_code, "limit": limit}
        )
        if self._error is not None:
            raise self._error
        if self._search_result is not None:
            return self._search_result
        # Default: one candidate mirroring the canned resolve result, so a test
        # that only cares about the search plumbing needs no extra setup.
        return GeocodeSearchResult(
            candidates=(
                GeocodeCandidate(
                    display_name=self._result.display_name,
                    osm_type=self._result.osm_type,
                    osm_id=self._result.osm_id,
                    country_code=self._result.country_code,
                    place_type="city",
                    bbox=(0.0, 0.0, 1.0, 1.0),
                    geojson_geometry=self._result.geojson_geometry,
                ),
            ),
            filtered_out=0,
        )

    def reverse_country_code(self, lon: float, lat: float) -> str | None:
        self.calls.append({"reverse_lon": lon, "reverse_lat": lat})
        return self._reverse_country_code

    def locate_address(
        self, query: str, *, viewbox: tuple[float, float, float, float]
    ) -> AddressPoint | None:
        self.calls.append({"address_viewbox": viewbox})
        if self._error is not None:
            raise self._error
        return self._address_point


__all__ = ["FakeGeocodingService", "make_geocode_result"]
