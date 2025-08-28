"""Indicators API endpoints."""

from fastapi import APIRouter, HTTPException, BackgroundTasks
import asyncio
from typing import List
from ghsci.api.models import IndicatorSchema, RunIndicatorRequest, RunIndicatorResponse, JobResponse
from ghsci.spatial.indicators.registry import get_indicator_schema, LayerLoaderFactory, _INDICATORS
from ghsci.api.services.jobs_store import JobStore
from ghsci.api.services.job_logs_store import JobLogStore
from ghsci.api.services.job_runner import job_runner
import hashlib
import json
import traceback
import time
from datetime import datetime, timezone
import uuid
import os
from ghsci.settings import settings

router = APIRouter()

def compute_param_hash(indicator_id, parameters, layers):
    # 🔄 TEMPORARILY MODIFIED: Add timestamp to make each job unique
    # TODO: Revert to original hash generation when duplicate prevention is re-enabled
    param_blob = json.dumps({
        "indicator_id": indicator_id,
        "parameters": parameters,
        "layers": layers,
        "timestamp": time.time(),  # Add current timestamp to make each job unique
    }, sort_keys=True, default=str)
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
async def run_indicator(indicator_id: str, request: RunIndicatorRequest, background_tasks: BackgroundTasks) -> RunIndicatorResponse:
    try:
        schema = get_indicator_schema(indicator_id)
        
        # Validate that all required layers are provided (but don't load them yet)
        for lname, spec in schema.input_layers.items():
            if lname not in request.layers:
                raise HTTPException(status_code=400, detail=f"Missing layer source for '{lname}'")
        
        # Layer loading moved to job execution phase for proper timing
        # loader_factory = LayerLoaderFactory()
        # loaded_layers = {}
        # for lname, spec in schema.input_layers.items():
        #     if lname not in request.layers:
        #         raise HTTPException(status_code=400, detail=f"Missing layer source for '{lname}'")
        #     try:
        #         loaded_layer = loader_factory.load_layer(spec, request.layers[lname])
        #         loaded_layers[lname] = loaded_layer
        #     except Exception as e:
        #         traceback.print_exc()
        #         raise HTTPException(status_code=400, detail=f"Failed to load layer '{lname}': {e}")
        param_hash = compute_param_hash(
            indicator_id,
            request.parameters,
            {k: (v.model_dump() if hasattr(v, 'model_dump') else v) for k, v in request.layers.items()}
        )
        
        # Generate deterministic job_id based on request parameters (without timestamp)
        deterministic_seed = f"{indicator_id}-{param_hash}"
        job_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, deterministic_seed))
        
        async with JobStore() as job_store:
            # 🔄 TEMPORARILY DISABLED: Duplicate job prevention
            # TODO: Re-enable duplicate prevention by uncommenting the next 3 lines when needed
            # existing = await job_store.get_job_by_param_hash(param_hash)
            # if existing:
            #     return RunIndicatorResponse(jobId=existing.id, status=existing.status, message="Job already exists")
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
                q = getattr(src, 'query', None) or {}
                place = q.get('place') if isinstance(q, dict) else None
                if place:
                    location_name = str(place).strip().lower().replace(' ', '_')
                    break
        except Exception:
            location_name = None
        rpm = ResultPathManager(location_name=location_name)
        log_path = rpm.get_job_log_path(job_id, indicator_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Create the actual log file
        with open(log_path, "w") as f:
            f.write(f"Job {job_id} created at {now.isoformat()}\n")
        
        async with JobLogStore() as log_store:
            await log_store.create_log_entry(job_id, str(log_path))
        # Enqueue job to the in-process runner (lifespan-managed)
        job_runner.enqueue(job_id, indicator_id, request.model_dump())
        return RunIndicatorResponse(jobId=job_id, indicator_id=indicator_id, status="queued", message="Job submitted")
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Indicator execution failed: {e}")
