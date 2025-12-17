"""
Geocoding API endpoints for place search and details.
"""

import logging
from typing import List, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/v1/geocoding", tags=["geocoding"])
logger = logging.getLogger(__name__)


class SearchItem(BaseModel):
    id: str  # Prefixed OSM id (N|W|R123)
    display_name: str


class SearchResponse(BaseModel):
    places: List[SearchItem]
    total: int


@router.get("/search", response_model=SearchResponse)
async def search(
    request: Request,
    q: str = Query(
        ..., min_length=3, max_length=100, description="Search query (3-100 characters)"
    ),
    limit: int = Query(5, ge=1, le=50, description="Maximum number of results"),
    countrycodes: Optional[str] = Query(
        None, description="Comma-separated country codes"
    ),
    accept_language: Optional[str] = Query(
        None, description="IETF BCP 47 language tag (e.g. en, it-IT)"
    ),
):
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

    limit = min(limit or 5, 10)

    logger.info(
        "geocoding.search.request",
        extra={
            "q": q[:120],
            "limit": limit,
            "countrycodes": countrycodes or None,
            "accept_language": accept_language,
        },
    )

    try:
        service = request.app.state.geocoding_service
        result = await service.search(
            query=q,
            limit=limit,
            countrycodes=countrycodes,
            accept_language=accept_language,
        )
        items = [SearchItem(**p) for p in result.get("places", [])]
        logger.info(
            "geocoding.search.response", extra={"count": len(items), "q": q[:120]}
        )
        return SearchResponse(places=items, total=len(items))
    except HTTPException:
        raise
    except (httpx.ReadTimeout, httpx.ConnectTimeout):
        raise HTTPException(status_code=504, detail="Geocoding provider timeout")
    except httpx.HTTPStatusError as e:
        code = e.response.status_code
        if code == 429:
            raise HTTPException(status_code=429, detail="Geocoding rate limited")
        if code == 503:
            raise HTTPException(
                status_code=503, detail="Geocoding provider unavailable"
            )
        raise HTTPException(status_code=502, detail="Geocoding upstream error")
    except Exception:
        logger.exception("geocoding.search.error", extra={"q": q[:120]})
        raise HTTPException(status_code=500, detail="Geocoding search failed")


@router.get("/details/{prefixed_id}")
async def details(
    request: Request,
    prefixed_id: str,
    accept_language: Optional[str] = Query(
        None, description="IETF BCP 47 language tag (e.g. en, it-IT)"
    ),
):
    logger.info("geocoding.details.request", extra={"id": prefixed_id})
    try:
        service = request.app.state.geocoding_service
        feature = await service.details(
            prefixed_id=prefixed_id, accept_language=accept_language
        )
        if not feature:
            logger.warning(
                f"[GEOCODING] /details/{prefixed_id} - Place not found or not polygonal"
            )
            raise HTTPException(status_code=404, detail="Place not found")
        geom_type = (
            feature.get("geometry", {}).get("type")
            if isinstance(feature, dict)
            else None
        )
        logger.info(
            "geocoding.details.response",
            extra={"id": prefixed_id, "geometry_type": geom_type},
        )
        return feature
    except HTTPException:
        raise
    except Exception:
        logger.exception("geocoding.details.error", extra={"id": prefixed_id})
        raise HTTPException(status_code=500, detail="Failed to get place details")
