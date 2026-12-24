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
    AddressPoint,
    GeocodeCandidate,
    GeocodeResult,
    GeocodeSearchResult,
    GeocodingNotFound,
    GeocodingUnavailable,
)
from ghsci.retrying import RetryPolicy, retry_transient

_LOG = logging.getLogger("ghsci.geocoding.nominatim")

_AREAL_TYPES = frozenset({"Polygon", "MultiPolygon"})

# Douglas-Peucker tolerance (degrees) applied to SEARCH results only. Ten
# candidate boundaries at full precision is megabytes on the wire for a payload
# whose geometry is never the study area; ~0.0005 deg is well under a pixel at
# the zoom a picker previews at, and simplification preserves the GeoJSON
# `type`, so `_is_areal` is unaffected. The authoritative `geocode()` request
# does NOT carry it — see `_search_candidates_request`.
_SEARCH_POLYGON_THRESHOLD = 0.0005

# How long a search waits for the request lock before shedding. `_throttle`
# sleeps INSIDE the lock, so the holder owns it for >= min_interval_s; a search
# that waits that long is already superseded by the next keystroke. Shedding as
# 503 keeps the picker responsive and leaves the authoritative resolve path
# first in line.
_SEARCH_LOCK_TIMEOUT_S = 0.5

# The same wait for one address, which nobody retypes while it is looked up: a few
# turns at one request a second, so people asking in the same second all get an answer.
_ADDRESS_LOCK_TIMEOUT_S = 4.0

# What a search may spend ONCE it holds the lock. The 0.5 s above bounds how long
# a search WAITS; without these it was unbounded in how long it HOLDS, and the
# hold is what starves the authoritative path: `_get`'s default budget is four
# attempts at a 30 s timeout, and a server-sent `Retry-After` becomes a delay
# floor that `maximum_delay_seconds` deliberately does not cap
# (`retrying.retry_transient`). One keystroke answered with `429 Retry-After: 300`
# would therefore sleep 300 s three times while `geocode()` and
# `reverse_country_code()` — which take the same lock untimed — wait behind it.
# One attempt, short timeout: a picker that cannot be answered quickly should
# shed as 503, not queue the resolve behind it.
_SEARCH_ATTEMPTS = 1
_SEARCH_TIMEOUT_S = 5.0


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
        pinned = osm_type is not None and osm_id is not None
        payload = {
            "q": (query or "").strip().lower(),
            "cc": ((country_code or "").strip().lower() or None),
            # A pinned request goes to /lookup, which ignores `which_result`
            # entirely — folding it in anyway would give one boundary two cache
            # entries and send a legacy draft back through the throttle for a
            # result it already has.
            "wr": None if pinned else which_result,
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

    def _search_cache_key(
        self, query: str, country_code: str | None, limit: int
    ) -> str:
        payload = {
            "q": (query or "").strip().lower(),
            "cc": ((country_code or "").strip().lower() or None),
            "limit": limit,
            "thr": _SEARCH_POLYGON_THRESHOLD,
        }
        # A separate namespace from `geocode:`: same query, different payload
        # (many simplified candidates vs one authoritative boundary).
        return f"geocode_search:{self._cache_version}:{canonical_digest(payload)}"

    def _search_from_cache(self, key: str | None) -> GeocodeSearchResult | None:
        """Cached candidates, or ``None`` for a miss / unreadable entry."""

        if key is None or self._cache is None:
            return None
        hit = self._cache.get(key)
        if hit is None:
            return None
        try:
            return GeocodeSearchResult.model_validate(hit)
        except Exception:  # noqa: BLE001 — schema drift is a miss, not an error
            _LOG.warning("discarding unreadable geocoding search cache entry")
            return None

    def _candidate_from_result(self, result: dict[str, Any]) -> GeocodeCandidate:
        return GeocodeCandidate(
            display_name=str(result.get("display_name") or ""),
            osm_type=result.get("osm_type"),
            osm_id=(
                int(result["osm_id"]) if result.get("osm_id") is not None else None
            ),
            country_code=self._country_code_from_result(result),
            # jsonv2 names the administrative level in `addresstype`; `type` is
            # the raw OSM tag value and is the only thing older payloads carry.
            place_type=(result.get("addresstype") or result.get("type") or None),
            bbox=self._bbox_from_result(result),
            geojson_geometry=result["geojson"],
        )

    @staticmethod
    def _bbox_from_result(
        result: dict[str, Any],
    ) -> tuple[float, float, float, float] | None:
        """Nominatim's ``boundingbox`` is ``[south, north, west, east]`` strings;
        every other bbox in GHSCI is lon/lat-ordered, so reorder here rather
        than leaving the swap to each caller."""

        raw = result.get("boundingbox")
        if not isinstance(raw, (list, tuple)) or len(raw) != 4:
            return None
        try:
            south, north, west, east = (float(value) for value in raw)
        except (TypeError, ValueError):
            return None
        return (west, south, east, north)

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

            # Narrowed in the branch rather than via a precomputed bool: mypy
            # only learns `osm_type`/`osm_id` are non-None from the `is not None`
            # test itself.
            if osm_type is not None and osm_id is not None:
                pinned = True
                url, params = self._lookup_request(osm_type, osm_id)
            else:
                pinned = False
                url, params = self._search_request(query, country_code)

            raw = self._get(url, params)
            results = self._parse(raw, url)
            # /lookup answers with exactly one row, so a `which_result` a legacy
            # draft still carries alongside a pin would index past the end and
            # raise GeocodingNotFound for a boundary we can resolve exactly. The
            # pin IS the disambiguation; drop the index when it is present.
            chosen = self._select(
                results,
                which_result=None if pinned else which_result,
                query=query,
            )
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

    def search(
        self,
        query: str,
        *,
        country_code: str | None = None,
        limit: int | None = None,
    ) -> GeocodeSearchResult:
        """Ranked areal candidates for a free-text query (no exception on zero).

        Shares the throttle, the retry policy and the result cache with
        ``geocode`` but NOT its cache key or its request bytes: the candidates
        request adds ``polygon_threshold`` so ten boundaries stay small, and a
        simplified polygon must never be served to a caller that asked for the
        authoritative one.
        """

        max_results = int(limit) if limit is not None else self._max_results
        key = (
            self._search_cache_key(query, country_code, max_results)
            if self._cache is not None
            else None
        )
        cached = self._search_from_cache(key)
        if cached is not None:
            return cached

        # Bounded acquire, unlike `geocode`'s `with self._request_lock`: a
        # keystroke-rate caller must shed rather than queue behind the 1 req/s
        # throttle (and FastAPI does not cancel a threadpool call when the
        # client disconnects, so queueing here burns real upstream seconds).
        if not self._request_lock.acquire(timeout=_SEARCH_LOCK_TIMEOUT_S):
            raise GeocodingUnavailable(
                "Nominatim is busy with another request; retry the search."
            )
        try:
            cached = self._search_from_cache(key)
            if cached is not None:
                return cached

            url, params = self._search_candidates_request(
                query, country_code, max_results
            )
            results = self._parse(
                self._get(
                    url,
                    params,
                    attempts=_SEARCH_ATTEMPTS,
                    timeout_s=_SEARCH_TIMEOUT_S,
                ),
                url,
            )
            candidates = tuple(
                self._candidate_from_result(result)
                for result in results
                if self._is_areal(result)
            )
            found = GeocodeSearchResult(
                candidates=candidates,
                filtered_out=len(results) - len(candidates),
            )
            if key is not None and self._cache is not None:
                self._cache.set(key, found.model_dump())
            return found
        finally:
            self._request_lock.release()

    def locate_address(
        self, query: str, *, viewbox: tuple[float, float, float, float]
    ) -> AddressPoint | None:
        """The best match for a street address inside ``viewbox`` (west, south,
        east, north), or ``None``.

        A person's address: it never touches ``self._cache`` and is in no log
        record or exception text (``_get`` and ``_parse`` put the response body
        and URL in theirs, so every failure is re-raised generic, ``from None``).
        Bounded like ``search``: one attempt and a short timeout, after waiting
        at most ``_ADDRESS_LOCK_TIMEOUT_S`` for its turn at 1 req/s.
        """
        # httpx logs each request's full URL, query included, at INFO;
        # observability.configure_logging holds it at WARNING. Keep that.
        if not self._request_lock.acquire(timeout=_ADDRESS_LOCK_TIMEOUT_S):
            raise GeocodingUnavailable("Nominatim is busy; retry the lookup.")
        try:
            url = f"{self._endpoint}/search"
            params = {
                "q": query,
                "format": "jsonv2",
                "limit": 1,
                "bounded": 1,
                "viewbox": ",".join(str(v) for v in viewbox),
            }
            try:
                found = self._parse(
                    self._get(
                        url,
                        params,
                        attempts=_SEARCH_ATTEMPTS,
                        timeout_s=_SEARCH_TIMEOUT_S,
                    ),
                    url,
                )
            except GeocodingUnavailable:
                raise GeocodingUnavailable(
                    "The address lookup is unavailable."
                ) from None
        finally:
            self._request_lock.release()
        if not found:
            return None
        try:
            top = found[0]
            return AddressPoint(
                label=top["display_name"].strip(),
                lon=float(top["lon"]),
                lat=float(top["lat"]),
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            raise GeocodingUnavailable("The address lookup is unavailable.") from None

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

    def _search_candidates_request(
        self, query: str, country_code: str | None, limit: int
    ) -> tuple[str, dict[str, Any]]:
        """The ranked-search request, simplified and re-limited for a picker.

        Built by copying ``_search_request`` rather than by parameterising it:
        ``geocode`` must keep sending byte-identical params, or its cache
        namespace would end up half full-precision and half simplified with no
        version to invalidate on.
        """

        url, params = self._search_request(query, country_code)
        return url, {
            **params,
            "limit": limit,
            "polygon_threshold": _SEARCH_POLYGON_THRESHOLD,
        }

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

    def _get(
        self,
        url: str,
        params: dict[str, Any],
        *,
        attempts: int | None = None,
        timeout_s: float | None = None,
    ) -> bytes:
        """GET with ≤1 req/s throttle and bounded exponential backoff.

        ``attempts`` and ``timeout_s`` cap the budget for one call. They exist
        for ``search``: it runs at keystroke rate behind the same process-wide
        lock as the authoritative requests, so it must not be able to hold that
        lock for the full retry ladder. Omitted, the authoritative budget applies
        — ``geocode`` and ``reverse_country_code`` are unchanged.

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
        max_attempts = self._max_retries + 1 if attempts is None else max(1, attempts)
        per_attempt_timeout = self._timeout_s if timeout_s is None else timeout_s
        policy = RetryPolicy(
            max_attempts=max_attempts,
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
                    timeout=per_attempt_timeout,
                    follow_redirects=True,
                )
            except httpx.HTTPError as exc:
                raise _TransientNominatimError(str(exc)) from exc
            if resp.status_code == 200:
                return bytes(resp.content)
            if resp.status_code in (429, 503) or resp.status_code >= 500:
                retry_after = _parse_retry_after(resp.headers.get("retry-after"))
                if (
                    retry_after is not None
                    and retry_after > policy.maximum_delay_seconds
                ):
                    # The floor is not capped (``retry_transient``): waiting it
                    # out would hold the request lock, and the run, that long.
                    raise GeocodingUnavailable(
                        f"Nominatim returned {resp.status_code} and asks for "
                        f"{retry_after:.0f} s before the next request"
                    )
                raise _TransientNominatimError(
                    f"Nominatim returned {resp.status_code} for {url}",
                    retry_after_s=retry_after,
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
                f"Nominatim unreachable after {max_attempts} attempts "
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
