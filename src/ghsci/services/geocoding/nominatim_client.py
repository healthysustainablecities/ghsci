"""Geocoding service using Nominatim API (no local cache)."""

import asyncio
from typing import Any, Dict, List, Optional

import httpx


class GeocodingService:
    """Simple geocoding service calling Nominatim directly."""

    # Default polygon simplification threshold
    POLYGON_THRESHOLD = 0.001

    def __init__(self) -> None:
        self.base_url = "https://nominatim.openstreetmap.org"
        self.user_agent = "GHSCI/1.0 (https://github.com/your-org/ghsci)"
        self.rate_limit_delay = (
            0.1  # 100ms between requests (Nominatim allows 1 req/sec)
        )

    async def _make_request(
        self,
        endpoint: str,
        params: Dict[str, Any],
        accept_language: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Make a request to Nominatim API."""
        url = f"{self.base_url}/{endpoint}"
        headers = {
            "User-Agent": self.user_agent,
            "Accept-Language": (accept_language or "en"),
        }

        async with httpx.AsyncClient() as client:
            response = await client.get(url, params=params, headers=headers)
            response.raise_for_status()
            result = response.json()

        # Rate limiting
        await asyncio.sleep(self.rate_limit_delay)

        return result

    async def search_places(
        self,
        query: str,
        limit: int = 15,
        countrycodes: Optional[str] = None,
        namedetails: bool = True,
        accept_language: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search for places using Nominatim (rich payload)."""
        params = {
            "q": query,
            "format": "json",
            "limit": limit,
            "addressdetails": "0",
            "namedetails": "1" if namedetails else "0",
            "polygon_geojson": "0",  # No polygon data for search
        }

        if countrycodes:
            params["countrycodes"] = countrycodes
        # removed viewbox/bounded support

        result = await self._make_request(
            "search", params, accept_language=accept_language
        )

        # Process results to extract useful information
        # Filter to administrative boundaries only (no geometry filtering for search)
        places = []
        for item in result:
            try:
                if str(item.get("class", "")) != "boundary":
                    continue
                if str(item.get("type", "")) not in ("administrative", "political"):
                    continue
            except Exception:
                continue

            # For search, we only need basic info - no geometry required
            place = {
                "display_name": item.get("display_name", ""),
                "osm_id": str(item.get("osm_id"))
                if item.get("osm_id") is not None
                else None,
                "lat": float(item["lat"]) if item.get("lat") else None,
                "lon": float(item["lon"]) if item.get("lon") else None,
                "bbox": [float(x) for x in item["boundingbox"]]
                if item.get("boundingbox")
                else None,
                "place_type": item.get("type", "unknown"),
                "feature": None,  # No feature data for search
            }
            places.append(place)

        # Deduplicate by display name (case-insensitive)
        unique_places = []
        seen_names = set()
        for p in places:
            name_key = (p.get("display_name") or "").strip().lower()
            if name_key in seen_names:
                continue
            seen_names.add(name_key)
            unique_places.append(p)

        return {"places": unique_places, "total": len(unique_places)}

    async def search_names(
        self,
        query: str,
        limit: int = 10,
        countrycodes: Optional[str] = None,
        accept_language: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Minimal search returning only display_name and osm_id for speed.
        Filters to administrative/political boundaries and deduplicates by display_name.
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

        names: List[Dict[str, Optional[str]]] = []
        for item in result:
            try:
                if str(item.get("class", "")) != "boundary":
                    continue
                if str(item.get("type", "")) not in ("administrative", "political"):
                    continue
            except Exception:
                continue
            names.append(
                {
                    "display_name": item.get("display_name", ""),
                    "osm_id": str(item.get("osm_id"))
                    if item.get("osm_id") is not None
                    else None,
                }
            )

        # Deduplicate by display_name (case-insensitive)
        unique: List[Dict[str, Optional[str]]] = []
        seen = set()
        for p in names:
            key = (p.get("display_name") or "").strip().lower()
            if key in seen:
                continue
            seen.add(key)
            unique.append(p)

        return {"places": unique, "total": len(unique)}

    async def get_place_details(
        self,
        osm_id: str,
        namedetails: bool = True,
        polygon_geojson: bool = True,
        polygon_threshold: float = None,
        accept_language: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Get detailed information about a specific place by OSM ID."""
        # Nominatim expects OSM IDs to be prefixed with type (N, W, R)
        # For now, assume it's a relation (R) if no prefix is provided
        prefixed_osm_id = osm_id if osm_id.startswith(("N", "W", "R")) else f"R{osm_id}"

        params = {
            "osm_ids": prefixed_osm_id,
            "format": "json",
            "addressdetails": "0",
            "namedetails": "1" if namedetails else "0",
            "polygon_geojson": "1" if polygon_geojson else "0",
            "polygon_threshold": polygon_threshold or self.POLYGON_THRESHOLD,
        }

        result = await self._make_request(
            "lookup", params, accept_language=accept_language
        )

        if not result:
            return None

        # Process the first result
        item = result[0]

        # Accept only polygonal geometries from lookup
        geojson = item.get("geojson", {})
        if not (
            isinstance(geojson, dict)
            and geojson.get("type") in ("Polygon", "MultiPolygon")
        ):
            return None
        feature = {
            "type": "Feature",
            "geometry": geojson,
            "properties": {
                "display_name": item.get("display_name", ""),
                "osm_id": str(item.get("osm_id"))
                if item.get("osm_id") is not None
                else None,
                "place_type": item.get("type", "unknown"),
            },
        }

        return {
            "display_name": item.get("display_name", ""),
            "osm_id": str(item.get("osm_id"))
            if item.get("osm_id") is not None
            else None,
            "lat": float(item["lat"]) if item.get("lat") else None,
            "lon": float(item["lon"]) if item.get("lon") else None,
            "bbox": [float(x) for x in item["boundingbox"]]
            if item.get("boundingbox")
            else None,
            "place_type": item.get("type", "unknown"),
            "feature": feature,
        }
