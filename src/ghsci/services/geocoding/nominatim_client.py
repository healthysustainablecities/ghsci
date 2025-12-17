"""Geocoding service using Nominatim API with safe throttling.

Minimal, robust client:
- Single shared httpx.AsyncClient
- Concurrency-safe 1 rps throttle (per-process)
- Simple search and details helpers
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional

import httpx

_OSM_PREFIX = {"node": "N", "way": "W", "relation": "R"}


DEFAULT_BASE_URL = "https://nominatim.openstreetmap.org"
DEFAULT_USER_AGENT = "ghsci/1.0 (+https://github.com/healthysustainablecities/ghsci)"
DEFAULT_CONTACT = "rschifan@gmail.com"
DEFAULT_RPS = 1.0


class GeocodingService:
    """Nominatim client with concurrency-safe throttling and retries."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        user_agent: Optional[str] = None,
        contact: Optional[str] = None,
        rps: float = DEFAULT_RPS,
        timeout: Optional[httpx.Timeout] = None,
    ) -> None:
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.user_agent = user_agent or DEFAULT_USER_AGENT
        self._contact = (contact if contact is not None else DEFAULT_CONTACT).strip()
        if not self._contact:
            logging.getLogger(__name__).warning(
                "GeocodingService running without contact info in User-Agent; set DEFAULT_CONTACT or pass contact=..."
            )

        # HTTP client
        self._client = httpx.AsyncClient(
            timeout=timeout
            or httpx.Timeout(connect=5.0, read=10.0, write=10.0, pool=5.0)
        )

        # Throttling (≥1 req/sec recommended by Nominatim)
        # Safety margin over 1.0s
        min_interval = 1.0 / max(1e-6, rps)
        self._min_interval = max(1.0, min_interval) + 0.1
        self._rate_lock = asyncio.Lock()
        self._last_at = 0.0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _throttle(self) -> None:
        async with self._rate_lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_at)
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            self._last_at = now

    async def _make_request(
        self,
        endpoint: str,
        params: Dict[str, Any],
        *,
        accept_language: Optional[str] = None,
    ) -> Any:
        url = f"{self.base_url}/{endpoint}"
        ua = (
            self.user_agent
            if not self._contact
            else f"{self.user_agent}; {self._contact}"
        )
        headers = {
            "User-Agent": ua,
            "Accept-Language": (accept_language or "en"),
            "Accept": "application/json",
        }

        max_retries = 3
        backoff = 0.5
        last_exc: Optional[Exception] = None
        for attempt in range(1, max_retries + 1):
            try:
                await self._throttle()
                resp = await self._client.get(url, params=params, headers=headers)
                resp.raise_for_status()
                return resp.json()
            except (
                httpx.ReadTimeout,
                httpx.ConnectTimeout,
                httpx.WriteTimeout,
                httpx.TransportError,
            ) as e:
                last_exc = e
                if attempt == max_retries:
                    raise
                await asyncio.sleep(backoff * attempt)
            except httpx.HTTPStatusError as e:
                if e.response.status_code in (429, 503):
                    retry_after = float(e.response.headers.get("Retry-After", "1") or 1)
                    if attempt == max_retries:
                        raise
                    await asyncio.sleep(max(retry_after, backoff * attempt))
                    continue
                raise
        if last_exc:
            raise last_exc
        return {}

    async def search(
        self,
        *,
        query: str,
        limit: int = 10,
        countrycodes: Optional[str] = None,
        accept_language: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search places and administrative boundaries. Returns prefixed IDs.

        Response: {"places": [{"id": "N|W|R123", "display_name": str}], "total": int}
        """
        params = {
            "q": query,
            "format": "json",
            "limit": limit,
            "addressdetails": "0",
            "namedetails": "0",
            "polygon_geojson": "0",
        }
        if countrycodes:
            params["countrycodes"] = countrycodes

        result = await self._make_request(
            "search", params, accept_language=accept_language
        )

        def is_relevant(item: Dict[str, Any]) -> bool:
            cls = str(item.get("class", ""))
            typ = str(item.get("type", ""))
            if cls == "boundary" and typ in ("administrative", "political"):
                return True
            if cls == "place" and typ in (
                "city",
                "town",
                "village",
                "hamlet",
                "suburb",
                "neighbourhood",
            ):
                return True
            return False

        places: List[Dict[str, str]] = []
        for item in result:
            try:
                if not is_relevant(item):
                    continue
                osm_id_raw = item.get("osm_id")
                osm_type = str(item.get("osm_type", "")).lower()
                if osm_id_raw is None or osm_type not in _OSM_PREFIX:
                    continue
                pref = _OSM_PREFIX[osm_type]
                places.append(
                    {
                        "id": f"{pref}{osm_id_raw}",
                        "display_name": item.get("display_name", ""),
                    }
                )
            except Exception:
                continue

        # Deduplicate by id
        unique: List[Dict[str, str]] = []
        seen = set()
        for p in places:
            pid = p["id"]
            if pid in seen:
                continue
            seen.add(pid)
            unique.append(p)

        return {"places": unique, "total": len(unique)}

    async def details(
        self,
        *,
        prefixed_id: str,
        accept_language: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Lookup a single object by prefixed OSM ID (e.g., R123).

        Returns a GeoJSON Feature with polygonal geometry or None if not polygon.
        """
        if not prefixed_id or prefixed_id[0] not in ("N", "W", "R"):
            raise ValueError("details requires a prefixed OSM id starting with N/W/R")

        params = {
            "osm_ids": prefixed_id,
            "format": "json",
            "addressdetails": "0",
            "namedetails": "0",
            "polygon_geojson": "1",
        }
        result = await self._make_request(
            "lookup", params, accept_language=accept_language
        )
        if not result:
            return None
        item = result[0]
        geojson = item.get("geojson", {})
        if not (
            isinstance(geojson, dict)
            and geojson.get("type") in ("Polygon", "MultiPolygon")
        ):
            return None
        return {
            "type": "Feature",
            "geometry": geojson,
            "properties": {
                "id": prefixed_id,
                "display_name": item.get("display_name", ""),
            },
        }
