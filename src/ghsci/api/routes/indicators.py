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
from datetime import datetime, timezone
import uuid
import os

router = APIRouter()

def compute_param_hash(indicator_id, parameters, layers):
    param_blob = json.dumps({
        "indicator_id": indicator_id,
        "parameters": parameters,
        "layers": layers,
    }, sort_keys=True)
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
        loader_factory = LayerLoaderFactory()
        loaded_layers = {}
        for lname, spec in schema.input_layers.items():
            if lname not in request.layers:
                raise HTTPException(status_code=400, detail=f"Missing layer source for '{lname}'")
            try:
                loaded_layer = loader_factory.load_layer(spec, request.layers[lname])
                loaded_layers[lname] = loaded_layer
            except Exception as e:
                traceback.print_exc()
                raise HTTPException(status_code=500, detail=f"Failed to load layer '{lname}': {e}")
        param_hash = compute_param_hash(
            indicator_id,
            request.parameters,
            {k: v.model_dump() if hasattr(v, 'model_dump') else v for k, v in request.layers.items()}
        )
        async with JobStore() as job_store:
            existing = await job_store.get_job_by_param_hash(param_hash)
            if existing:
                return RunIndicatorResponse(jobId=existing.id, status=existing.status, message="Job already exists")
            now = datetime.now(timezone.utc)
            job_id = str(uuid.uuid4())
            job = JobResponse(
                id=job_id,
                param_hash=param_hash,
                status="queued",
                createdAt=now,
                startedAt=None,
                finishedAt=None,
                error=None,
                notes=[],
                outputs={},
                progress=0.0,
                modifiedAt=now,
            )
            await job_store.create_job(job)
        logs_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "../../../../logs")
        logs_dir = os.path.abspath(logs_dir)
        os.makedirs(logs_dir, exist_ok=True)
        log_path = os.path.join(logs_dir, f"job_{job_id}.log")
        with open(log_path, "a") as f:
            f.write(f"Job {job_id} created at {now.isoformat()}\n")
        async with JobLogStore() as log_store:
            await log_store.create_log_entry(job_id, log_path)
        # Enqueue job to the in-process runner (lifespan-managed)
        job_runner.enqueue(job_id, indicator_id, request.model_dump())
        return RunIndicatorResponse(jobId=job_id, status="queued", message="Job submitted")
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Indicator execution failed: {e}")
