"""Indicators API endpoints."""

import logging

logger = logging.getLogger(__name__)

import asyncio
import hashlib
import json
import os
import time
import traceback
import uuid
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, BackgroundTasks, HTTPException

from ghsci.api.exceptions import ValidationError
from ghsci.api.models import (
    IndicatorSchema,
    JobResponse,
    RunIndicatorRequest,
    RunIndicatorResponse,
)

# Import modules instead of symbols so tests can patch e.g. ghsci.api.services.jobs_store.JobStore
from ghsci.api.services import job_logs_store as job_logs_store_module
from ghsci.api.services import jobs_store as jobs_store_module
from ghsci.api.services.job_runner import job_runner
from ghsci.settings import settings
from ghsci.spatial.indicators.registry import (
    _INDICATORS,
    LayerLoaderFactory,
    get_indicator_schema,
)

router = APIRouter()


def compute_param_hash(indicator_id, parameters, layers):
    # 🔄 TEMPORARILY MODIFIED: Add timestamp to make each job unique
    # TODO: Revert to original hash generation when duplicate prevention is re-enabled
    param_blob = json.dumps(
        {
            "indicator_id": indicator_id,
            "parameters": parameters,
            "layers": layers,
            "timestamp": time.time(),  # Add current timestamp to make each job unique
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha1(param_blob.encode()).hexdigest()


@router.get("/indicators", response_model=List[IndicatorSchema])
async def list_indicators() -> List[IndicatorSchema]:
    ids = [schema_func[0].id for schema_func in _INDICATORS.values()]
    return [schema_func[0] for schema_func in _INDICATORS.values()]


@router.get("/indicators/{indicator_id}/schema", response_model=IndicatorSchema)
async def get_indicator_schema_endpoint(indicator_id: str) -> IndicatorSchema:
    try:
        schema = get_indicator_schema(indicator_id)
        return schema
    except Exception as e:
        raise HTTPException(status_code=404, detail="Indicator schema not found")


@router.post("/indicators/{indicator_id}/run", response_model=RunIndicatorResponse)
async def run_indicator(
    indicator_id: str,
    request: RunIndicatorRequest,
    background_tasks: BackgroundTasks,
    force_new: bool = False,
) -> RunIndicatorResponse:
    """Run an indicator with optional force new job creation.

    Args:
        indicator_id: The ID of the indicator to run.
        request: The request containing parameters and layers.
        force_new: If True, creates a new job even if duplicate parameters exist (default False).

    Returns:
        RunIndicatorResponse with job ID and status.

    Raises:
        HTTPException: 400 for validation errors, 500 for internal errors.
    """
    try:
        schema = get_indicator_schema(indicator_id)

        # Lenient validation: Set defaults for missing required parameters
        for key, param_schema in schema.parameters.items():
            if key not in request.parameters:
                if param_schema.required and param_schema.default is not None:
                    request.parameters[key] = param_schema.default
                elif param_schema.required:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Missing required parameter '{key}' with no default",
                    )
                else:
                    request.parameters[key] = (
                        param_schema.default
                        if param_schema.default is not None
                        else None
                    )

        # Basic LayerSource validation
        for lname, layer_source in request.layers.items():
            if lname not in schema.input_layers:
                raise HTTPException(status_code=400, detail=f"Unknown layer '{lname}'")
            if layer_source.source_type == "file" and not layer_source.path:
                raise HTTPException(
                    status_code=400,
                    detail=f"Layer '{lname}' requires path for file source",
                )
            # Add more validations as needed for other source_types

        # Validate that all required layers are provided
        for lname, spec in schema.input_layers.items():
            if lname not in request.layers:
                raise HTTPException(
                    status_code=400, detail=f"Missing layer source for '{lname}'"
                )
    except HTTPException:
        # Re-raise HTTPExceptions as-is (validation errors)
        raise
    except Exception as e:
        # Handle other exceptions (like indicator not found)
        logger.error(f"Indicator validation failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Indicator validation failed: {e}")

    try:
        param_hash = compute_param_hash(
            indicator_id,
            request.parameters,
            {
                k: (v.model_dump() if hasattr(v, "model_dump") else v)
                for k, v in request.layers.items()
            },
        )

        # Generate deterministic job_id based on request parameters (without timestamp)
        deterministic_seed = f"{indicator_id}-{param_hash}"
        job_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, deterministic_seed))

        async with jobs_store_module.JobStore() as job_store:
            # TODO: Implement full dedup with caching strategy (e.g., Redis for distributed) when scaling needed
            if not force_new:
                existing = await job_store.get_job_by_param_hash(param_hash)
                if existing:
                    return RunIndicatorResponse(
                        jobId=existing.id,
                        indicator_id=indicator_id,
                        status=existing.status,
                        message="Using existing job",
                    )
            now = datetime.now(timezone.utc)
            job = JobResponse(
                id=job_id,
                indicator_id=indicator_id,
                param_hash=param_hash,
                status="queued",
                createdAt=now,
                startedAt=None,
                finishedAt=None,
                error=None,
                outputs={},
                progress=0.0,
                modifiedAt=now,
            )
            await job_store.create_job(job)
        # Create log file in job output directory instead of separate logs directory
        from ghsci.api.services.job_executor import ResultPathManager

        # Use place (if provided) for the base output/log directory; fallback to region
        location_name = None
        try:
            for _lname, src in (request.layers or {}).items():
                q = getattr(src, "query", None) or {}
                place = q.get("place") if isinstance(q, dict) else None
                if place:
                    location_name = str(place).strip().lower().replace(" ", "_")
                    break
        except Exception:
            location_name = None
        rpm = ResultPathManager(location_name=location_name)
        log_path = rpm.get_job_log_path(job_id, indicator_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)

        # Create the actual log file
        with open(log_path, "w") as f:
            f.write(f"Job {job_id} created at {now.isoformat()}\n")

        # Log path entry is best-effort: do not fail the request if the DB is locked/unavailable
        try:
            async with job_logs_store_module.JobLogStore() as log_store:
                await log_store.create_log_entry(job_id, str(log_path))
        except Exception:
            logger.warning(
                "JobLogStore unavailable; skipping log DB entry for job %s",
                job_id,
                exc_info=True,
            )
        # Enqueue job to the in-process runner (lifespan-managed)
        job_runner.enqueue(job_id, indicator_id, request.model_dump())
        return RunIndicatorResponse(
            jobId=job_id,
            indicator_id=indicator_id,
            status="queued",
            message="Job submitted",
        )
    except Exception as e:
        logger.error(f"Indicator execution failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Indicator execution failed: {e}")
