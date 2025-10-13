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
    JobEvent,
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
    # Debug logging
    logger.info(f"🎯 Received indicator run request for: {indicator_id}")
    logger.info(f"📋 Request parameters: {request.parameters}")
    logger.info(f"🗂️ Request layers: {request.layers}")
    logger.info(f"🔄 Force new: {force_new}")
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
        # Check if active project exists before proceeding
        from ghsci.settings.loader import get_active_project, get_active_project_name

        project_id = get_active_project()
        if not project_id:
            raise HTTPException(
                status_code=400,
                detail="No active project selected. Please select or create a project before running indicators.",
            )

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

            # Get active project ID
            from ghsci.settings.loader import get_active_project

            project_id = get_active_project()
            if not project_id:
                raise HTTPException(
                    status_code=400,
                    detail="No active project selected. Please select a project first.",
                )

            job = JobResponse(
                id=job_id,
                indicator_id=indicator_id,
                param_hash=param_hash,
                status="queued",
                project_id=project_id,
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
        import yaml

        from ghsci.api.services.job_executor import ResultPathManager

        # Read the project's config.yaml directly as the source of truth
        from ghsci.settings.loader import get_active_project_name, get_projects_root

        project_name = get_active_project_name()
        projects_root = get_projects_root()
        config_path = projects_root / project_name / "config.yaml"

        region_name = "default"
        if config_path.exists():
            with open(config_path, "r") as f:
                config = yaml.safe_load(f)
                region_config = config.get("region", {})
                # Try different region name fields in order of preference
                region_name = (
                    region_config.get("name")
                    or region_config.get("place")
                    or region_config.get("file")
                    or "default"
                )

        rpm = ResultPathManager(region=region_name)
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

        # Emit immediate 'queued' status and 0% progress over SSE so UI updates instantly
        try:
            from ghsci.api.services.event_bus import event_bus

            await event_bus.publish(
                JobEvent(
                    type="status",
                    job_id=job_id,
                    indicator=indicator_id,
                    data={
                        "step": "queued",
                        "message": "Job queued",
                        "indicator": indicator_id,
                    },
                )
            )
            await event_bus.publish(
                JobEvent(
                    type="progress",
                    job_id=job_id,
                    indicator=indicator_id,
                    data={"step": "queued", "progress": 0.0, "indicator": indicator_id},
                )
            )
        except Exception:
            # If SSE publish fails, continue; REST remains source of truth
            logger.warning(
                "Failed to publish immediate queued events for %s",
                job_id,
                exc_info=True,
            )

        # Debug logging
        logger.info(f"🚀 Job submitted successfully: {job_id}")
        logger.info(f"📊 Job details - indicator_id: {indicator_id}, status: queued")

        response = RunIndicatorResponse(
            jobId=job_id,
            indicator_id=indicator_id,
            status="queued",
            message="Job submitted",
        )

        logger.info(f"📤 Returning response: {response.model_dump()}")
        return response
    except RuntimeError as e:
        # Handle RuntimeError about no active project
        error_msg = str(e)
        if "No active project" in error_msg:
            logger.warning(f"Project error: {error_msg}")
            raise HTTPException(status_code=400, detail=error_msg)
        else:
            logger.error(f"Runtime error: {error_msg}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"Runtime error: {error_msg}")
    except ValueError as e:
        # Handle validation errors with more specific error messages
        error_msg = str(e)
        if "Invalid place name" in error_msg or "No location found" in error_msg:
            logger.warning(f"Geocoding error: {error_msg}")
            raise HTTPException(status_code=400, detail=error_msg)
        else:
            logger.error(f"Validation error: {error_msg}", exc_info=True)
            raise HTTPException(status_code=400, detail=error_msg)
    except Exception as e:
        logger.error(f"Indicator execution failed: {e}", exc_info=True)
        # Provide more user-friendly error messages for common issues
        error_msg = str(e)
        if "geocoding" in error_msg.lower() or "nominatim" in error_msg.lower():
            raise HTTPException(
                status_code=400,
                detail=f"Unable to find the specified location. Please check the spelling and try a more specific location.",
            )
        else:
            raise HTTPException(
                status_code=500, detail=f"Indicator execution failed: {error_msg}"
            )
