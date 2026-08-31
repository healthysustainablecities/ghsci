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

import json
import logging
import threading
import time
from typing import Any

from ghsci._hashing import canonical_digest
from ghsci.caching import Cache
from ghsci.geocoding import (
    GeocodeResult,
    GeocodingNotFound,
    GeocodingUnavailable,
)
from ghsci.retrying import RetryPolicy, retry_transient

_LOG = logging.getLogger("ghsci.geocoding.nominatim")

_AREAL_TYPES = frozenset({"Polygon", "MultiPolygon"})


class _TransientNominatimError(Exception):
    """Retryable transport/server failure, carrying any ``Retry-After`` the
    server named so the retry helper can floor its delay on it."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


def _parse_retry_after(value: str | None) -> float | None:
    """Seconds form only; an HTTP-date ``Retry-After`` falls back to the
    exponential schedule (returns ``None``), as the old inline loop did."""
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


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
        cache: Cache | None = None,
        cache_version: str = "v1",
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
        # Result cache (Nominatim policy *requires* caching). ``None`` disables
        # it. ``cache_version`` is folded into the key so a parse-logic change
        # on deploy invalidates old entries rather than serving stale shapes.
        self._cache = cache
        self._cache_version = cache_version

    def _cache_key(
        self,
        query: str,
        country_code: str | None,
        which_result: int | None,
        osm_type: str | None,
        osm_id: int | None,
    ) -> str:
        payload = {
            "q": (query or "").strip().lower(),
            "cc": ((country_code or "").strip().lower() or None),
            "wr": which_result,
            "ot": ((osm_type or "").strip().lower() or None),
            "oid": osm_id,
        }
        digest = canonical_digest(payload)
        return f"geocode:{self._cache_version}:{digest}"

    def _result_from_cache(self, data: Any) -> GeocodeResult | None:
        """Rebuild a cached result, or ``None`` if the stored shape no longer
        validates (schema drift) — treat that as a miss, not an error."""
        try:
            return GeocodeResult.model_validate(data)
        except Exception:  # noqa: BLE001
            _LOG.warning("discarding unreadable geocoding cache entry")
            return None

    def geocode(
        self,
        query: str,
        *,
        country_code: str | None = None,
        which_result: int | None = None,
        osm_type: str | None = None,
        osm_id: int | None = None,
    ) -> GeocodeResult:
        key = (
            self._cache_key(query, country_code, which_result, osm_type, osm_id)
            if self._cache is not None
            else None
        )
        # Fast path: cache hit returns WITHOUT taking the throttle lock.
        if key is not None and self._cache is not None:
            hit = self._cache.get(key)
            if hit is not None:
                result = self._result_from_cache(hit)
                if result is not None:
                    return result

        # Miss path: hold the request lock across the whole resolve so (a) the
        # ≤1 req/s throttle is honoured and (b) N concurrent identical misses
        # collapse to ONE upstream call (single-flight) — a stampede would
        # breach the policy and get us banned.
        with self._request_lock:
            # Double-checked: another thread may have populated it while we
            # waited for the lock.
            if key is not None and self._cache is not None:
                hit = self._cache.get(key)
                if hit is not None:
                    result = self._result_from_cache(hit)
                    if result is not None:
                        return result

            if osm_type is not None and osm_id is not None:
                url, params = self._lookup_request(osm_type, osm_id)
            else:
                url, params = self._search_request(query, country_code)

            raw = self._get(url, params)
            results = self._parse(raw, url)
            chosen = self._select(results, which_result=which_result, query=query)
            result = GeocodeResult(
                geojson_geometry=chosen["geojson"],
                display_name=chosen.get("display_name", query),
                osm_type=chosen.get("osm_type"),
                osm_id=(
                    int(chosen["osm_id"]) if chosen.get("osm_id") is not None else None
                ),
                country_code=self._country_code_from_result(chosen),
                raw_bytes=raw,
            )
            # Cache successful resolutions only — GeocodingNotFound /
            # GeocodingUnavailable propagate above WITHOUT being cached, so a
            # transient outage isn't frozen in.
            if key is not None and self._cache is not None:
                self._cache.set(key, result.model_dump())
            return result

    def reverse_country_code(self, lon: float, lat: float) -> str | None:
        """Reverse-geocode a lon/lat point to an ISO alpha-2 country code."""

        key = (
            f"reverse_country:{self._cache_version}:"
            f"{round(float(lon), 6)}:{round(float(lat), 6)}"
            if self._cache is not None
            else None
        )
        if key is not None and self._cache is not None:
            hit = self._cache.get(key)
            if isinstance(hit, str):
                return hit

        with self._request_lock:
            if key is not None and self._cache is not None:
                hit = self._cache.get(key)
                if isinstance(hit, str):
                    return hit

            raw = self._get(
                f"{self._endpoint}/reverse",
                {
                    "lat": lat,
                    "lon": lon,
                    "format": "jsonv2",
                    "addressdetails": 1,
                    "zoom": 3,
                    "accept-language": "en",
                },
            )
            import json

            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise GeocodingUnavailable(
                    f"Nominatim returned non-JSON for reverse lookup: {exc}"
                ) from exc
            if not isinstance(data, dict):
                raise GeocodingUnavailable(
                    "Nominatim returned an unexpected reverse payload shape "
                    f"(expected object, got {type(data).__name__})."
                )
            code = self._country_code_from_result(data)
            if key is not None and self._cache is not None and code is not None:
                self._cache.set(key, code)
            return code

    # ---- request construction ---------------------------------------

    def _search_request(
        self, query: str, country_code: str | None
    ) -> tuple[str, dict[str, Any]]:
        params: dict[str, Any] = {
            "q": query,
            "format": "jsonv2",
            "polygon_geojson": 1,
            "addressdetails": 1,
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
            "addressdetails": 1,
            "accept-language": "en",
        }
        return f"{self._endpoint}/lookup", params

    # ---- transport (throttle + retry/backoff) -----------------------

    def _get(self, url: str, params: dict[str, Any]) -> bytes:
        """GET with ≤1 req/s throttle and bounded exponential backoff.

        The caller (``geocode``) holds ``self._request_lock`` for the whole
        miss path, so this method does NOT re-acquire it (the lock is not
        reentrant). That single lock provides both the throttle and the
        single-flight guarantee. Returns the raw body bytes; raises
        :class:`GeocodingUnavailable` once retries are exhausted.

        The throttle (1 req/s policy) stays local; the wait-and-try-again
        shape is ``ghsci.retrying`` like every other transient in the app.
        No jitter, deliberately: this client is single-flight behind the
        request lock, so there is no herd to break up, and the server's
        ``Retry-After`` rides in as a per-failure floor instead.
        """
        import httpx

        headers = {"User-Agent": self._user_agent}
        policy = RetryPolicy(
            max_attempts=self._max_retries + 1,
            initial_delay_seconds=1.0,
            backoff_multiplier=2.0,
            maximum_delay_seconds=60.0,
            jitter=False,
        )

        def _attempt() -> bytes:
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
                raise _TransientNominatimError(str(exc)) from exc
            if resp.status_code == 200:
                return bytes(resp.content)
            if resp.status_code in (429, 503) or resp.status_code >= 500:
                raise _TransientNominatimError(
                    f"Nominatim returned {resp.status_code} for {url}",
                    retry_after_s=_parse_retry_after(resp.headers.get("retry-after")),
                )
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

        try:
            return retry_transient(
                _attempt,
                policy=policy,
                retry_on=_TransientNominatimError,
                min_delay_from=lambda exc: getattr(exc, "retry_after_s", None),
                on_retry=lambda attempt, exc, delay: _LOG.warning(
                    "Nominatim retry %d/%d after %.1fs",
                    attempt,
                    self._max_retries,
                    delay,
                ),
                # Call-time lookup so tests that monkeypatch ``time.sleep``
                # still neutralize the waits (the default binds at import).
                sleep=time.sleep,
            )
        except _TransientNominatimError as exc:
            raise GeocodingUnavailable(
                f"Nominatim unreachable after {self._max_retries + 1} attempts "
                f"({url}): {exc.__cause__ or exc}"
            ) from exc

    def _throttle(self) -> None:
        if self._last_request_monotonic is not None:
            elapsed = time.monotonic() - self._last_request_monotonic
            wait = self._min_interval_s - elapsed
            if wait > 0:
                time.sleep(wait)
        self._last_request_monotonic = time.monotonic()

    # ---- response parsing + areal selection -------------------------

    @staticmethod
    def _parse(raw: bytes, url: str) -> list[dict[str, Any]]:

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

    @staticmethod
    def _country_code_from_result(result: dict[str, Any]) -> str | None:
        address = result.get("address")
        if not isinstance(address, dict):
            return None
        code = address.get("country_code")
        if not isinstance(code, str) or len(code.strip()) != 2:
            return None
        return code.strip().upper()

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
