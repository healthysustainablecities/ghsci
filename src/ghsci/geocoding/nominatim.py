"""OSM Nominatim adapter for the :class:`GeocodingService` port.

Resolves a place name to an administrative-boundary polygon via the
Nominatim ``/search`` endpoint with ``polygon_geojson=1`` (or ``/lookup``
when an ``osm_type``+``osm_id`` is pinned). Nominatim is the de-facto
industry-standard free geocoder that returns boundary *polygons* (not just
points), shares OSM lineage with the rest of GHSCI, and is self-hostable.

Operational compliance with the public Nominatim usage policy is built in
(the policy is binding, not advisory):

- a descriptive **User-Agent** identifying the application is required;
- a **≤1 request/second** throttle (``min_interval_s``);
- **retry with exponential backoff**, honouring ``Retry-After`` on ``429`` /
  ``503`` / ``5xx``;
- **caching** of results (the loader writes the raw response to the Raw zone;
  Nominatim's policy requires caching on the client side).

Not every Nominatim result is areal — ``polygon_geojson=1`` returns a
``Point``/``LineString`` for many places (small localities, POI-type hits).
The adapter therefore selects the first **areal** result (or validates the
explicit ``which_result``), and raises :class:`GeocodingNotFound` when no
polygon is available rather than silently accepting a point.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from ghsci.geocoding import (
    GeocodeResult,
    GeocodingNotFound,
    GeocodingUnavailable,
)

_LOG = logging.getLogger("ghsci.geocoding.nominatim")

_AREAL_TYPES = frozenset({"Polygon", "MultiPolygon"})

# Nominatim /lookup wants a single-letter osm_type prefix.
_OSM_TYPE_PREFIX = {"node": "N", "way": "W", "relation": "R"}


class NominatimGeocoder:
    """``GeocodingService`` backed by an OSM Nominatim endpoint."""

    def __init__(
        self,
        *,
        endpoint: str,
        user_agent: str,
        timeout_s: float = 30.0,
        max_results: int = 10,
        min_interval_s: float = 1.0,
        max_retries: int = 3,
    ) -> None:
        if not user_agent or not user_agent.strip():
            # Calling the public endpoint without a descriptive UA violates
            # the usage policy and gets the client blocked. Fail loud.
            raise ValueError(
                "NominatimGeocoder requires a non-empty, descriptive "
                "User-Agent (Nominatim usage policy). Configure "
                "GHSCI_GEOCODING__USER_AGENT."
            )
        self._endpoint = endpoint.rstrip("/")
        self._user_agent = user_agent
        self._timeout_s = timeout_s
        self._max_results = max_results
        self._min_interval_s = min_interval_s
        self._max_retries = max_retries
        self._last_request_monotonic: float | None = None
        self._request_lock = threading.Lock()

    def geocode(
        self,
        query: str,
        *,
        country_code: str | None = None,
        which_result: int | None = None,
        osm_type: str | None = None,
        osm_id: int | None = None,
    ) -> GeocodeResult:
        if osm_type is not None and osm_id is not None:
            url, params = self._lookup_request(osm_type, osm_id)
        else:
            url, params = self._search_request(query, country_code)

        raw = self._get(url, params)
        results = self._parse(raw, url)
        chosen = self._select(results, which_result=which_result, query=query)
        return GeocodeResult(
            geojson_geometry=chosen["geojson"],
            display_name=chosen.get("display_name", query),
            osm_type=chosen.get("osm_type"),
            osm_id=int(chosen["osm_id"]) if chosen.get("osm_id") is not None else None,
            raw_bytes=raw,
        )

    # ---- request construction ---------------------------------------

    def _search_request(
        self, query: str, country_code: str | None
    ) -> tuple[str, dict[str, Any]]:
        params: dict[str, Any] = {
            "q": query,
            "format": "jsonv2",
            "polygon_geojson": 1,
            "limit": self._max_results,
            # Pin language so display_name is deterministic across runs.
            "accept-language": "en",
        }
        if country_code:
            params["countrycodes"] = country_code.lower()
        return f"{self._endpoint}/search", params

    def _lookup_request(self, osm_type: str, osm_id: int) -> tuple[str, dict[str, Any]]:
        prefix = _OSM_TYPE_PREFIX.get(osm_type.lower())
        if prefix is None:
            raise ValueError(
                f"NominatimGeocoder: osm_type must be one of "
                f"{sorted(_OSM_TYPE_PREFIX)}; got {osm_type!r}."
            )
        params = {
            "osm_ids": f"{prefix}{osm_id}",
            "format": "jsonv2",
            "polygon_geojson": 1,
            "accept-language": "en",
        }
        return f"{self._endpoint}/lookup", params

    # ---- transport (throttle + retry/backoff) -----------------------

    def _get(self, url: str, params: dict[str, Any]) -> bytes:
        """GET with ≤1 req/s throttle and bounded exponential backoff.

        Returns the raw response body bytes. Raises
        :class:`GeocodingUnavailable` once retries are exhausted.
        """
        import httpx

        headers = {"User-Agent": self._user_agent}
        last_exc: Exception | None = None
        with self._request_lock:
            for attempt in range(self._max_retries + 1):
                self._throttle()
                try:
                    resp = httpx.get(
                        url,
                        params=params,
                        headers=headers,
                        timeout=self._timeout_s,
                        follow_redirects=True,
                    )
                except httpx.HTTPError as exc:
                    last_exc = exc
                    self._backoff(attempt, None)
                    continue
                if resp.status_code == 200:
                    return resp.content
                if resp.status_code in (429, 503) or resp.status_code >= 500:
                    last_exc = GeocodingUnavailable(
                        f"Nominatim returned {resp.status_code} for {url}"
                    )
                    self._backoff(attempt, resp.headers.get("retry-after"))
                    continue
                # 4xx other than 429 — a client error that won't fix on retry.
                hint = ""
                if resp.status_code == 403:
                    hint = (
                        " — Nominatim blocks invalid/placeholder User-Agents; set "
                        "GHSCI_GEOCODING__USER_AGENT to a real contact "
                        "(not an example.org address)."
                    )
                raise GeocodingUnavailable(
                    f"Nominatim returned {resp.status_code} for {url}: "
                    f"{resp.text[:200]!r}{hint}"
                )
        raise GeocodingUnavailable(
            f"Nominatim unreachable after {self._max_retries + 1} attempts "
            f"({url}): {last_exc}"
        ) from last_exc

    def _throttle(self) -> None:
        if self._last_request_monotonic is not None:
            elapsed = time.monotonic() - self._last_request_monotonic
            wait = self._min_interval_s - elapsed
            if wait > 0:
                time.sleep(wait)
        self._last_request_monotonic = time.monotonic()

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        if attempt >= self._max_retries:
            return
        delay = 2.0**attempt
        if retry_after:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass  # HTTP-date Retry-After — fall back to exponential
        _LOG.warning(
            "Nominatim retry %d/%d after %.1fs", attempt + 1, self._max_retries, delay
        )
        time.sleep(delay)

    # ---- response parsing + areal selection -------------------------

    @staticmethod
    def _parse(raw: bytes, url: str) -> list[dict[str, Any]]:
        import json

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise GeocodingUnavailable(
                f"Nominatim returned non-JSON for {url}: {exc}"
            ) from exc
        if not isinstance(data, list):
            raise GeocodingUnavailable(
                f"Nominatim returned an unexpected payload shape for {url} "
                f"(expected a list, got {type(data).__name__})."
            )
        return data

    @staticmethod
    def _is_areal(result: dict[str, Any]) -> bool:
        geojson = result.get("geojson")
        return isinstance(geojson, dict) and geojson.get("type") in _AREAL_TYPES

    def _select(
        self,
        results: list[dict[str, Any]],
        *,
        which_result: int | None,
        query: str,
    ) -> dict[str, Any]:
        if not results:
            raise GeocodingNotFound(
                f"Nominatim found no match for place query {query!r}."
            )
        if which_result is not None:
            # 1-based index into the ranked results, matching the osmnx
            # `which_result` convention; the chosen result must be areal.
            if not (1 <= which_result <= len(results)):
                raise GeocodingNotFound(
                    f"which_result={which_result} is out of range for "
                    f"query {query!r} ({len(results)} results returned)."
                )
            chosen = results[which_result - 1]
            if not self._is_areal(chosen):
                raise GeocodingNotFound(
                    f"which_result={which_result} for query {query!r} is "
                    f"{chosen.get('geojson', {}).get('type', 'non-areal')}, "
                    "not an areal boundary. Pick a result whose geometry is "
                    "a Polygon/MultiPolygon."
                )
            return chosen
        for result in results:
            if self._is_areal(result):
                return result
        candidates = ", ".join(repr(r.get("display_name", "?")) for r in results[:5])
        raise GeocodingNotFound(
            f"Nominatim returned {len(results)} result(s) for {query!r} but "
            f"none is an areal boundary polygon (candidates: {candidates}). "
            "Refine the query (add country/admin context) or supply a "
            "boundary file via region kind='file'."
        )


__all__ = ["NominatimGeocoder"]
