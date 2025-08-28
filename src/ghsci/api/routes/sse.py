from fastapi import APIRouter, Request, Query, HTTPException, Depends
from fastapi.responses import StreamingResponse
from sse_starlette.sse import EventSourceResponse
import json
import logging
from typing import AsyncGenerator
from ghsci.api.services.event_bus import event_bus
from ghsci.api.models import JobEvent

logger = logging.getLogger(__name__)
router = APIRouter()

async def validate_job_filter(job_id: str = Query(..., description="Job ID filter")):
    """Validate job filter parameter"""
    if job_id not in ["all"] and not job_id.strip():
        raise HTTPException(status_code=400, detail="Invalid job_id parameter")
    return job_id

async def validate_last_event_id(last_event_id: int = Query(0, description="Last event ID")):
    """Validate last event ID parameter"""
    if last_event_id < 0:
        raise HTTPException(status_code=400, detail="last_event_id must be non-negative")
    return last_event_id

@router.get("/jobs/stream")
async def stream_jobs(
    request: Request,
    job_id: str = Depends(validate_job_filter),
    last_event_id: int = Depends(validate_last_event_id)
):
    """Stream job events with proper frontend support"""
    
    async def event_generator() -> AsyncGenerator[dict, None]:
        try:
            async for event_data in event_bus.subscribe(job_id, last_event_id):
                # Check client disconnect
                if await request.is_disconnected():
                    logger.info("Client disconnected from job stream")
                    break
                
                # Format for frontend consumption
                yield {
                    "event": event_data["type"],
                    "id": str(event_data["id"]),
                    "data": json.dumps(event_data["data"]),
                    "retry": 5000  # 5 second retry
                }
                
        except Exception as e:
            logger.error(f"Error in job event stream: {e}")
            yield {
                "event": "error",
                "data": json.dumps({
                    "error": str(e),
                    "code": "STREAM_ERROR"
                })
            }
    
    return EventSourceResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "Connection": "keep-alive",
            "Access-Control-Allow-Origin": "*",  # Frontend CORS
            "Access-Control-Allow-Headers": "Cache-Control",
        }
    )

@router.get("/jobs/{job_id}/logs/stream")
async def stream_job_logs(
    request: Request,
    job_id: str,
    last_event_id: int = Depends(validate_last_event_id)
):
    """Stream job logs for frontend log viewer"""
    
    async def log_generator() -> AsyncGenerator[dict, None]:
        try:
            async for event_data in event_bus.subscribe(job_id, last_event_id):
                if await request.is_disconnected():
                    break
                
                # Only send log events
                if event_data["type"] == "log":
                    yield {
                        "event": "log",
                        "id": str(event_data["id"]),
                        "data": json.dumps(event_data["data"]),
                        "retry": 5000
                    }
                    
        except Exception as e:
            logger.error(f"Error in job log stream: {e}")
            yield {
                "event": "error",
                "data": json.dumps({
                    "error": str(e),
                    "code": "LOG_STREAM_ERROR"
                })
            }
    
    return EventSourceResponse(
        log_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
            "Connection": "keep-alive",
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "Cache-Control",
        }
    )

@router.get("/events/stats")
async def get_event_bus_stats():
    """Get event bus statistics for frontend monitoring"""
    return {
        "status": "healthy",
        "data": event_bus.get_stats()
    }

@router.get("/events/health")
async def health_check():
    """Health check endpoint for load balancers"""
    stats = event_bus.get_stats()
    is_healthy = (
        not stats["shutdown_requested"] and 
        stats["active_subscriptions"] >= 0
    )
    
    return {
        "status": "healthy" if is_healthy else "unhealthy",
        "details": stats
    }
