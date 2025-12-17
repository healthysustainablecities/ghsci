import asyncio
import logging

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from fastapi_sse import sse_response

from ghsci.api.models import JobUpdateEvent
from ghsci.api.services.job_stream import job_stream

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/jobs/stream")
async def stream_jobs(
    request: Request,
    job_id: str = Query(
        "all",
        description="Limit stream to a specific job ID (defaults to all jobs)",
        min_length=1,
    ),
):
    """Stream unified job updates for dashboards via SSE."""

    if getattr(request.app.state, "is_shutting_down", False):
        return Response(status_code=503, headers={"Connection": "close"})

    async def event_generator():
        try:
            async for update in job_stream.subscribe(job_id):
                if getattr(request.app.state, "is_shutting_down", False):
                    logger.info("Server shutting down, closing SSE stream")
                    break

                if await request.is_disconnected():
                    logger.info("Client disconnected from job stream")
                    break

                yield JobUpdateEvent.model_validate(update)
        except asyncio.CancelledError:
            logger.info("SSE stream cancelled")
        except Exception as exc:
            logger.exception("Error in job stream: %s", exc)

    return sse_response(event_generator())
