"""
Geocoding API endpoints for place search and details.
"""

from typing import List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ...services.geocoding.cached import GeocodingService

router = APIRouter(prefix="/api/v1/geocoding", tags=["geocoding"])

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


@router.get("/search", response_model=PlaceSearchResponse)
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
):
    """Search for places using geocoding service."""
    import logging

    logger = logging.getLogger(__name__)
    logger.info(
        f"[GEOCODING] /search called with q='{q}', limit={limit}, countrycodes={countrycodes}, namedetails={namedetails}"
    )

    try:
        result = await geocoding_service.search_places(
            query=q,
            limit=limit,
            countrycodes=countrycodes,
            # viewbox/bounded not supported
            namedetails=namedetails,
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
            f"[GEOCODING] /search returned {len(places)} results for query '{q}'"
        )
        for i, place in enumerate(places):
            logger.info(
                f"[GEOCODING]   Result {i+1}: {place.display_name} (osm_id={place.osm_id}, type={place.place_type}, has_feature={place.feature is not None})"
            )
        return PlaceSearchResponse(places=places, total=len(places))
    except Exception as e:
        # Log the error for debugging
        logger.error(f"[GEOCODING] /search failed for query '{q}': {str(e)}")
        raise HTTPException(status_code=500, detail="Geocoding search failed")


@router.get("/details/{osm_id}", response_model=PlaceSearchResult)
async def get_place_details(
    osm_id: str,
    namedetails: bool = Query(True, description="Include name details"),
    polygon_geojson: bool = Query(True, description="Include GeoJSON polygon"),
    polygon_threshold: float = Query(
        0.001, description="Polygon simplification threshold"
    ),
):
    """Get detailed information about a specific place by OSM ID."""
    import logging

    logger = logging.getLogger(__name__)
    logger.info(
        f"[GEOCODING] /details/{osm_id} called with namedetails={namedetails}, polygon_geojson={polygon_geojson}, polygon_threshold={polygon_threshold}"
    )

    try:
        result = await geocoding_service.get_place_details(
            osm_id=osm_id,
            namedetails=namedetails,
            polygon_geojson=polygon_geojson,
            polygon_threshold=polygon_threshold,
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

        logger.info(
            f"[GEOCODING] /details/{osm_id} returned successfully for '{place_result.display_name}'"
        )
        logger.info(
            f"[GEOCODING]   Details: type={place_result.place_type}, lat={place_result.lat}, lon={place_result.lon}"
        )
        logger.info(f"[GEOCODING]   Bbox: {place_result.bbox}")
        if place_result.feature:
            geom_type = place_result.feature.get("geometry", {}).get("type", "unknown")
            logger.info(f"[GEOCODING]   Feature: geometry_type={geom_type}")
        else:
            logger.info(f"[GEOCODING]   Feature: None")

        return place_result
    except HTTPException:
        raise
    except Exception as e:
        # Log the error for debugging
        logger.error(f"[GEOCODING] /details/{osm_id} failed: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to get place details")
