"""Job execution helpers: step-based progress and result path management.

This module provides two small, focused utilities used by the job executor:
- ResultPathManager: computes where to store outputs (region-based for now, easy to swap later)
- StepManager: emits standardized step-based status/progress events and logs

These utilities do NOT execute indicators themselves; they are infrastructure pieces
that keep the executor implementation minimal, consistent, and easy to extend.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Dict, Any
import asyncio
import inspect

from ghsci.settings import settings
from ghsci.api.services.jobs_store import JobStore
from ghsci.api.services.job_logs_store import JobLogStore
from ghsci.api.services.jobs_event_bus import job_event_bus
from ghsci.api.models import JobEvent
from ghsci.spatial.indicators.registry import get_indicator_schema, LayerLoaderFactory, _INDICATORS
from ghsci.api.models import RunIndicatorRequest
import traceback


class ResultPathManager:
    """Encapsulates where job outputs/logs should be written.

    Current policy (region-based):
      {output_dir}/{region}/indicators/{indicator_id}/job_{job_id}/

    Future policy (project-based) can be implemented by replacing this class
    or adding a strategy flag with minimal changes to callers.
    """

    def __init__(self, region: Optional[str] = None) -> None:
        self._region = region or settings.user.region
        self._output_dir: Path = settings.user.output_dir

    def get_job_output_dir(self, job_id: str, indicator_id: str) -> Path:
        base = self._output_dir / self._region / "indicators" / indicator_id / f"job_{job_id}"
        base.mkdir(parents=True, exist_ok=True)
        return base

    def make_output_file(self, job_id: str, indicator_id: str, filename: str) -> Path:
        """Create an output file path under the job directory (does not write the file)."""
        return self.get_job_output_dir(job_id, indicator_id) / filename


class StepManager:
    """Minimal step-based progress + logging + event emission.

    - Use next_step(step_key, message?) to advance the logical step and update progress.
    - Use log(message, level?, context?) to emit informational logs at any time.
    - Only step transitions affect progress; logs are informational and unlimited.

    Progress model: progress = (step_index + 1) / total_steps
    where steps is a fixed ordered list. Optional steps can be skipped simply by not calling next_step for them.
    """

    def __init__(
        self,
        job_id: str,
        steps: List[str],
    ) -> None:
        if not steps:
            raise ValueError("steps must be a non-empty list of step keys")
        self.job_id = job_id
        self.steps = steps
        self.step_index: int = -1

    async def next_step(self, step_key: str, message: Optional[str] = None) -> None:
        """Advance to the named step, update DB progress, and publish events.

        This function is idempotent for strictly increasing step order; callers should
        only move forward. It is safe to call for a subset of steps (skipping optional ones).
        """
        try:
            idx = self.steps.index(step_key)
        except ValueError:
            raise ValueError(f"Unknown step '{step_key}'. Known steps: {self.steps}")

        if idx <= self.step_index:
            # Ignore non-forward moves to keep semantics simple.
            return

        self.step_index = idx
        total = len(self.steps)
        # Step-based fraction in [0,1]
        progress = (self.step_index + 1) / total

        # Persist to DB and emit events
        async with JobStore() as store:
            job = await store.get_job(self.job_id)
            if job is None:
                return
            job.status = "running" if step_key != "completed" else "completed"
            job.progress = progress
            await store.update_job(job)

        # Publish status + progress events
        await job_event_bus.publish(JobEvent(
            type="status",
            job_id=self.job_id,
            data={
                "step": step_key,
                "step_number": self.step_index + 1,
                "total_steps": total,
                "message": message or "",
            },
        ))
        await job_event_bus.publish(JobEvent(
            type="progress",
            job_id=self.job_id,
            data={
                "step": step_key,
                "progress": progress,
            },
        ))

    async def log(self, message: str, level: str = "info", context: Optional[Dict[str, Any]] = None) -> None:
        """Emit an informational log line (streams + persists) without affecting progress."""
        # Persist a human-readable log line
        async with JobLogStore() as logs:
            await logs.write_log_line(self.job_id, message)

        # Stream a structured log event
        payload = {"level": level, "message": message}
        if context:
            payload["context"] = context
        await job_event_bus.publish(JobEvent(type="log", job_id=self.job_id, data=payload))


async def execute_indicator_worker(job_id: str, indicator_id: str, request: RunIndicatorRequest) -> None:
    """Background worker that executes an indicator job end-to-end.

    This function is intentionally minimal and relies on StepManager for
    DB updates, event streaming, and logging. It reloads layers based on the
    provided request and writes outputs to a region-based path.
    """
    steps = [
        "initializing",
        "loading_layers",
        # "validating_data",  # reserved; optionally emit if validation added
        "computing_indicator",
        "saving_results",
        "completed",
    ]
    stepper = StepManager(job_id=job_id, steps=steps)

    try:
        await stepper.next_step("initializing", message="Starting job execution")

        # CRITICAL FIX: Check indicator existence BEFORE calling get_indicator_schema
        if indicator_id not in _INDICATORS:
            error_msg = f"Indicator '{indicator_id}' not found in registry"
            await stepper.log(error_msg, level="error")
            async with JobStore() as store:
                job = await store.get_job(job_id)
                if job:
                    job.status = "failed"
                    job.error = error_msg
                    await store.update_job(job)
            await job_event_bus.publish(JobEvent(type="error", job_id=job_id, data={"error": error_msg}))
            return

        # Now safe to resolve schema and indicator function
        schema = get_indicator_schema(indicator_id)
        indicator_func = _INDICATORS[indicator_id][1]

        # Load layers
        await stepper.next_step("loading_layers", message="Loading input layers")
        loader_factory = LayerLoaderFactory()
        loaded_layers = {}
        for lname, spec in schema.input_layers.items():
            source = request.layers.get(lname)
            if source is None:
                error_msg = f"Missing layer source for '{lname}' in job {job_id}"
                await stepper.log(error_msg, level="error")
                raise ValueError(error_msg)
            
            # CRITICAL FIX: Support async layer loaders
            layer_obj = loader_factory.load_layer(spec, source)
            if inspect.isawaitable(layer_obj):
                layer_obj = await layer_obj
            
            loaded_layers[lname] = layer_obj
            await stepper.log("Loaded layer", context={"layer": lname, "job_id": job_id})

        # Compute indicator
        await stepper.next_step("computing_indicator", message="Running indicator computation")
        parameters = request.parameters or {}
        
        # CRITICAL FIX: Support async indicator functions
        result = indicator_func(loaded_layers, **parameters)
        if inspect.isawaitable(result):
            result_obj = await result
        else:
            result_obj = result

        # Save outputs
        await stepper.next_step("saving_results", message="Saving outputs")
        rpm = ResultPathManager()
        out_dir = rpm.get_job_output_dir(job_id, indicator_id)

        outputs = {}
        try:
            # Heuristics: support common geospatial objects
            # xarray.DataArray / Dataset with rioxarray
            import xarray as xr  # type: ignore
            has_xr = True
        except Exception:
            has_xr = False

        saved_any = False
        if has_xr:
            try:
                import rioxarray  # noqa: F401
                if hasattr(result_obj, "rio") and hasattr(result_obj.rio, "to_raster"):
                    tif_path = out_dir / "result.tif"
                    result_obj.rio.to_raster(str(tif_path))
                    outputs["geotiff"] = str(tif_path)
                    saved_any = True
            except Exception:
                # Fall through to other formats
                pass

        if not saved_any:
            try:
                import geopandas as gpd  # type: ignore
                if isinstance(result_obj, gpd.GeoDataFrame):
                    pq_path = out_dir / "result.parquet"
                    result_obj.to_parquet(str(pq_path))
                    outputs["parquet"] = str(pq_path)
                    saved_any = True
            except Exception:
                pass

        if not saved_any:
            # As a last resort, JSON dump (small results only)
            import json
            json_path = out_dir / "result.json"
            try:
                with open(json_path, "w") as f:
                    if hasattr(result_obj, "to_dict"):
                        json.dump(result_obj.to_dict(), f)
                    else:
                        json.dump({"result": str(result_obj)}, f)
                outputs["json"] = str(json_path)
            except Exception as e:
                await stepper.log(f"Failed to serialize result: {e}", level="error")

        # Update job outputs and complete
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.outputs = outputs
                await store.update_job(job)

        await stepper.next_step("completed", message="Job completed successfully")
        await job_event_bus.publish(JobEvent(type="complete", job_id=job_id, data={"outputs": outputs}))

    except Exception as e:
        # On any failure, mark job failed and emit error event
        err_msg = f"Job failed: {e}"
        await stepper.log(err_msg, level="error")
        await stepper.log(traceback.format_exc(), level="debug")
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.status = "failed"
                job.error = str(e)
                await store.update_job(job)
        await job_event_bus.publish(JobEvent(type="error", job_id=job_id, data={"error": str(e)}))



