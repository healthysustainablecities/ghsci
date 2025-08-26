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
import os

from ghsci.settings import settings
from ghsci.api.services.jobs_store import JobStore
from ghsci.api.services.job_logs_store import JobLogStore
from ghsci.api.services.jobs_event_bus import job_event_bus
from ghsci.api.models import JobEvent
from ghsci.spatial.indicators.registry import get_indicator_schema, LayerLoaderFactory, _INDICATORS
from ghsci.api.models import RunIndicatorRequest
import traceback
import time
from datetime import datetime, timezone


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

    def get_job_log_path(self, job_id: str, indicator_id: str) -> Path:
        """Get the log file path for a job (same directory as outputs)."""
        return self.get_job_output_dir(job_id, indicator_id) / f"job_{job_id}.log"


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
            
            # TIMESTAMP MANAGEMENT: Set startedAt when job starts executing
            if step_key == "initializing" and job.status == "queued":
                # CRITICAL FIX: Use UTC time explicitly to avoid timezone confusion
                job.startedAt = datetime.now(timezone.utc)
                job.status = "running"
            
            # TIMESTAMP MANAGEMENT: Set finishedAt when job completes
            elif step_key == "completed":
                # CRITICAL FIX: Use UTC time explicitly to avoid timezone confusion
                job.finishedAt = datetime.now(timezone.utc)
                job.status = "completed"
            
            # TIMESTAMP MANAGEMENT: Always update modifiedAt and progress
            # CRITICAL FIX: Use UTC time explicitly to avoid timezone confusion
            job.modifiedAt = datetime.now(timezone.utc)
            job.progress = progress
            
            # JobStore will handle Path conversion automatically
            await store.update_job(job)

        # Log the step message if provided
        if message:
            await self.log(message)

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
        try:
            # Persist a human-readable log line
            async with JobLogStore() as logs:
                await logs.write_log_line(self.job_id, message)
        except Exception as e:
            # If logging fails, don't fail the job, just print the error
            print(f"Failed to write log for job {self.job_id}: {e}")

        # Stream a structured log event
        try:
            payload = {"level": level, "message": message}
            if context:
                payload["context"] = context
            await job_event_bus.publish(JobEvent(type="log", job_id=self.job_id, data=payload))
        except Exception as e:
            # If event publishing fails, don't fail the job
            print(f"Failed to publish log event for job {self.job_id}: {e}")


async def execute_indicator_worker(job_id: str, indicator_id: str, request: RunIndicatorRequest) -> None:
    """Background worker that executes an indicator job end-to-end."""
    # Resolve timeout: settings.core.job_timeout_seconds > env GHSCI_JOB_TIMEOUT > default
    default_timeout = 1800  # 30 minutes
    if hasattr(settings.core, 'job_timeout_seconds'):
        JOB_TIMEOUT_SECONDS = settings.core.job_timeout_seconds  # type: ignore[attr-defined]
    else:
        env_val = os.getenv('GHSCI_JOB_TIMEOUT', default_timeout)
        try:
            JOB_TIMEOUT_SECONDS = int(env_val)
        except Exception as e:
            raise ValueError(f"Invalid GHSCI_JOB_TIMEOUT value: {env_val}") from e
    
    try:
        # Wrap entire execution in timeout
        await asyncio.wait_for(
            _execute_indicator_worker_impl(job_id, indicator_id, request),
            timeout=JOB_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        # Handle timeout as job failure
        error_msg = f"Job {job_id} timed out after {JOB_TIMEOUT_SECONDS} seconds"
        
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.status = "failed"
                job.error = error_msg
                job.finishedAt = datetime.now(timezone.utc)  # TIMESTAMP: Set completion time
                job.modifiedAt = datetime.now(timezone.utc)  # TIMESTAMP: Update modification time
                await store.update_job(job)
        
        await job_event_bus.publish(JobEvent(type="error", job_id=job_id, data={"error": error_msg}))
        raise RuntimeError(error_msg)


async def _execute_indicator_worker_impl(job_id: str, indicator_id: str, request: RunIndicatorRequest) -> None:
    """Internal implementation of indicator execution (extracted for timeout wrapping)."""
    
    # ✅ Start timing from the very beginning (includes layer loading)
    start_time = time.time()
    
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
        
        # ✅ Update job status to "running" with start time
        now = datetime.now(timezone.utc)
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.status = "running"
                job.startedAt = now
                job.modifiedAt = now
                await store.update_job(job)
        
        # Publish status update
        await job_event_bus.publish(JobEvent(type="status", job_id=job_id, data={"status": "running", "startedAt": now.isoformat()}))

        # CRITICAL FIX: Check indicator existence BEFORE calling get_indicator_schema
        if indicator_id not in _INDICATORS:
            error_msg = f"Indicator '{indicator_id}' not found in registry"
            await stepper.log(error_msg, level="error")
            async with JobStore() as store:
                job = await store.get_job(job_id)
                if job:
                    job.status = "failed"
                    job.error = error_msg
                    job.finishedAt = datetime.now(timezone.utc)  # TIMESTAMP: Set completion time
                    job.modifiedAt = datetime.now(timezone.utc)  # TIMESTAMP: Update modification time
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
                    # Name the raster output after the indicator
                    tif_path = out_dir / f"{indicator_id}.tif"
                    try:
                        # Create COG using rio-cogeo
                        import rasterio
                        from affine import Affine
                        from rio_cogeo.cogeo import cog_translate
                        from rio_cogeo.profiles import cog_profiles

                        vals = result_obj.values
                        transform = result_obj.rio.transform()
                        crs = result_obj.rio.crs

                        tmp_path = str(tif_path).replace(".tif", ".tmp.tif")
                        with rasterio.open(
                            tmp_path,
                            "w",
                            driver="GTiff",
                            height=vals.shape[0],
                            width=vals.shape[1],
                            count=1,
                            dtype=vals.dtype,
                            crs=crs.to_string() if crs is not None else None,
                            transform=Affine.from_gdal(transform.c, transform.a, transform.b, transform.f, transform.d, transform.e),
                        ) as dst:
                            dst.write(vals, 1)

                        profile = cog_profiles.get("deflate")
                        profile.update({"blocksize": 512})

                        cog_translate(
                            tmp_path,
                            str(tif_path),
                            dst_kwargs=profile,
                            overview_resampling="average",
                            in_memory=False,
                            quiet=True,
                        )

                        try:
                            import os
                            os.remove(tmp_path)
                        except Exception:
                            pass

                    except Exception:
                        # Fallback to GeoTIFF via rioxarray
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
                saved_any = True
            except Exception as e:
                await stepper.log(f"Failed to serialize result: {e}", level="error")

        # CRITICAL FIX: Ensure at least one output format was saved
        if not saved_any:
            error_msg = "Failed to save result in any supported format"
            await stepper.log(error_msg, level="error")
            raise RuntimeError(error_msg)

        # Update job outputs and complete
        # JobStore will handle Path conversion automatically
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.outputs = outputs
                job.status = "completed"
                job.finishedAt = datetime.now(timezone.utc)
                job.modifiedAt = datetime.now(timezone.utc)
                await store.update_job(job)

        # ✅ Calculate total execution time (includes layer loading)
        execution_time = time.time() - start_time
        await stepper.log(f"Job completed successfully in {execution_time:.2f} seconds", context={"execution_time": execution_time})

        await stepper.next_step("completed", message="Job completed successfully")
        await job_event_bus.publish(JobEvent(type="complete", job_id=job_id, data={"outputs": outputs, "execution_time": execution_time}))

    except Exception as e:
        # On any failure, mark job failed and emit error event
        err_msg = f"Job failed: {e}"
        await stepper.log(err_msg, level="error")
        await stepper.log(traceback.format_exc(), level="error")
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.status = "failed"
                job.error = str(e)
                job.finishedAt = datetime.now(timezone.utc)  # TIMESTAMP: Set completion time
                job.modifiedAt = datetime.now(timezone.utc)  # TIMESTAMP: Update modification time
                # JobStore will handle Path conversion automatically
                await store.update_job(job)
        await job_event_bus.publish(JobEvent(type="error", job_id=job_id, data={"error": str(e)}))
            



