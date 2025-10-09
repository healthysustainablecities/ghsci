"""
Geocoding API endpoints for place search and details.
"""

import logging
from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ...services.geocoding.nominatim_client import GeocodingService

router = APIRouter(prefix="/api/v1/geocoding", tags=["geocoding"])
logger = logging.getLogger(__name__)

# Initialize geocoding service (Nominatim-backed)
geocoding_service = GeocodingService()


class PlaceSearchResult(BaseModel):
    display_name: str
    osm_id: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None
    bbox: Optional[List[float]] = None
    place_type: str = "unknown"
    feature: Optional[dict] = None


class PlaceSearchResponse(BaseModel):
    places: List[PlaceSearchResult]
    total: int


class PlaceName(BaseModel):
    display_name: str
    osm_id: Optional[str] = None


class PlaceNamesResponse(BaseModel):
    places: List[PlaceName]
    total: int


@router.get(
    "/search", response_model=PlaceSearchResponse, response_model_exclude_none=True
)
async def search_places(
    q: str = Query(
        ..., min_length=3, max_length=100, description="Search query (3-100 characters)"
    ),
    limit: int = Query(5, ge=1, le=50, description="Maximum number of results"),
    countrycodes: Optional[str] = Query(
        None, description="Comma-separated country codes"
    ),
    # viewbox/bounded removed from service
    namedetails: bool = Query(True, description="Include name details"),
    accept_language: Optional[str] = Query(
        None, description="IETF BCP 47 language tag (e.g. en, it-IT)"
    ),
):
    """Search for places using geocoding service."""
    # Normalize inputs
    q = q.strip()
    if not q or len(q) < 3:
        raise HTTPException(
            status_code=422, detail="Query must be at least 3 characters after trimming"
        )
    if countrycodes:
        import re

        if not re.match(r"^[A-Za-z]{2}(,[A-Za-z]{2})*$", countrycodes):
            raise HTTPException(
                status_code=422,
                detail="Invalid countrycodes format; use comma-separated ISO-2 codes",
            )
        countrycodes = countrycodes.lower()

    # Cap limit to be gentle to providers
    limit = min(limit or 5, 10)

    logger.info(
        "geocoding.search.request",
        extra={
            "q": q[:120],
            "limit": limit,
            "countrycodes": countrycodes or None,
            "namedetails": namedetails,
            "accept_language": accept_language,
        },
    )

    try:
        result = await geocoding_service.search_places(
            query=q,
            limit=limit,
            countrycodes=countrycodes,
            # viewbox/bounded not supported
            namedetails=namedetails,
            accept_language=accept_language,
        )

        places = []
        for place in result.get("places", []):
            places.append(
                PlaceSearchResult(
                    display_name=place.get("display_name", ""),
                    osm_id=place.get("osm_id"),
                    lat=place.get("lat"),
                    lon=place.get("lon"),
                    bbox=place.get("bbox"),
                    place_type=place.get("place_type", "unknown"),
                    feature=place.get("feature"),
                )
            )

        logger.info(
            "geocoding.search.response", extra={"count": len(places), "q": q[:120]}
        )
        return PlaceSearchResponse(places=places, total=len(places))
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("geocoding.search.error", extra={"q": q[:120]})
        raise HTTPException(status_code=500, detail="Geocoding search failed")


@router.get(
    "/search/names", response_model=PlaceNamesResponse, response_model_exclude_none=True
)
async def search_place_names(
    q: str = Query(
        ..., min_length=3, max_length=100, description="Search query (3-100 characters)"
    ),
    limit: int = Query(
        5, ge=1, le=50, description="Maximum number of results (capped to 10)"
    ),
    countrycodes: Optional[str] = Query(
        None, description="Comma-separated country codes"
    ),
    accept_language: Optional[str] = Query(
        None, description="IETF BCP 47 language tag (e.g. en, it-IT)"
    ),
):
    """Minimal search endpoint that returns only display_name and osm_id."""
    # Normalize inputs
    q = q.strip()
    if not q or len(q) < 3:
        raise HTTPException(
            status_code=422, detail="Query must be at least 3 characters after trimming"
        )
    if countrycodes:
        import re

        if not re.match(r"^[A-Za-z]{2}(,[A-Za-z]{2})*$", countrycodes):
            raise HTTPException(
                status_code=422,
                detail="Invalid countrycodes format; use comma-separated ISO-2 codes",
            )
        countrycodes = countrycodes.lower()

    # Cap limit to be gentle to providers
    limit = min(limit or 5, 10)

    logger.info(
        "geocoding.search_names.request",
        extra={
            "q": q[:120],
            "limit": limit,
            "countrycodes": countrycodes or None,
            "accept_language": accept_language,
        },
    )

    try:
        result = await geocoding_service.search_names(
            query=q,
            limit=limit,
            countrycodes=countrycodes,
            accept_language=accept_language,
        )
        names: List[PlaceName] = [
            PlaceName(display_name=p.get("display_name", ""), osm_id=p.get("osm_id"))
            for p in result.get("places", [])
        ]
        logger.info(
            "geocoding.search_names.response", extra={"count": len(names), "q": q[:120]}
        )
        return PlaceNamesResponse(places=names, total=len(names))
    except HTTPException:
        raise
    except Exception:
        logger.exception("geocoding.search_names.error", extra={"q": q[:120]})
        raise HTTPException(status_code=500, detail="Geocoding search (names) failed")


@router.get(
    "/details/{osm_id}",
    response_model=PlaceSearchResult,
    response_model_exclude_none=True,
)
async def get_place_details(
    osm_id: str,
    namedetails: bool = Query(True, description="Include name details"),
    polygon_geojson: bool = Query(True, description="Include GeoJSON polygon"),
    polygon_threshold: float = Query(
        0.001, description="Polygon simplification threshold (degrees)"
    ),
    accept_language: Optional[str] = Query(
        None, description="IETF BCP 47 language tag (e.g. en, it-IT)"
    ),
):
    """Get detailed information about a specific place by OSM ID."""
    # Clamp threshold to a safe range
    try:
        polygon_threshold = float(polygon_threshold)
    except Exception:
        polygon_threshold = 0.001
    polygon_threshold = max(0.0, min(0.01, polygon_threshold))

    logger.info(
        "geocoding.details.request",
        extra={
            "osm_id": osm_id,
            "namedetails": namedetails,
            "polygon_geojson": polygon_geojson,
            "polygon_threshold": polygon_threshold,
            "accept_language": accept_language,
        },
    )

    try:
        result = await geocoding_service.get_place_details(
            osm_id=osm_id,
            namedetails=namedetails,
            polygon_geojson=polygon_geojson,
            polygon_threshold=polygon_threshold,
            accept_language=accept_language,
        )

        if not result:
            logger.warning(f"[GEOCODING] /details/{osm_id} - Place not found")
            raise HTTPException(status_code=404, detail="Place not found")

        place_result = PlaceSearchResult(
            display_name=result.get("display_name", ""),
            osm_id=result.get("osm_id"),
            lat=result.get("lat"),
            lon=result.get("lon"),
            bbox=result.get("bbox"),
            place_type=result.get("place_type", "unknown"),
            feature=result.get("feature"),
        )

        geom_type = None
        if place_result.feature:
            geom_type = place_result.feature.get("geometry", {}).get("type")
        logger.info(
            "geocoding.details.response",
            extra={
                "osm_id": osm_id,
                "display_name": place_result.display_name,
                "place_type": place_result.place_type,
                "lat": place_result.lat,
                "lon": place_result.lon,
                "bbox": place_result.bbox,
                "geometry_type": geom_type,
            },
        )

        return place_result
    except HTTPException:
        raise
    except Exception:
        logger.exception("geocoding.details.error", extra={"osm_id": osm_id})
        raise HTTPException(status_code=500, detail="Failed to get place details")
