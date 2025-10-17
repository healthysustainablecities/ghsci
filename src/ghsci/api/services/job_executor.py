"""Job execution helpers: step-based progress and result path management.

This module provides two small, focused utilities used by the job executor:
- ResultPathManager: computes where to store outputs (region-based for now, easy to swap later)
- StepManager: emits standardized step-based status/progress events and logs

These utilities do NOT execute indicators themselves; they are infrastructure pieces
that keep the executor implementation minimal, consistent, and easy to extend.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ghsci.api.models import JobEvent, RunIndicatorRequest
from ghsci.api.services import job_logs
from ghsci.api.services.event_bus import event_bus
from ghsci.api.services.jobs_store import JobStore
from ghsci.settings import settings
from ghsci.spatial.indicators.registry import (
    _INDICATORS,
    LayerLoaderFactory,
    get_indicator_schema,
)
from ghsci.utils.paths import compute_job_output_dir, sanitize_directory_name


class ResultPathManager:
    """Encapsulates where job outputs/logs should be written.

    Current policy (region-based):
      {output_dir}/{region}/indicators/{indicator_id}/job_{job_id}/

    """

    def __init__(
        self, region: Optional[str] = None, location_name: Optional[str] = None
    ) -> None:
        # Use only what's explicitly passed - no fallback to global settings
        raw_name = (location_name or region) or "default"
        self._base_name = sanitize_directory_name(raw_name)
        # Get output directory dynamically based on current active project
        self._output_dir: Path = self._get_output_dir()

    def _get_output_dir(self) -> Path:
        """Get output directory based on current active project."""
        from ghsci.settings.loader import get_project_output_dir

        return get_project_output_dir()

    def get_job_output_dir(self, job_id: str, indicator_id: str) -> Path:
        # Delegate to shared path utility for consistency
        return compute_job_output_dir(self._base_name, indicator_id, job_id)

    def make_output_file(self, job_id: str, indicator_id: str, filename: str) -> Path:
        """Create an output file path under the job directory (does not write the file)."""
        return self.get_job_output_dir(job_id, indicator_id) / filename

    def get_job_log_path(self, job_id: str, indicator_id: str) -> Path:
        """Get the log file path for a job (same directory as outputs)."""
        return self.get_job_output_dir(job_id, indicator_id) / f"job_{job_id}.log"


async def _mark_job_failed(job_id: str, error_msg: str) -> None:
    """Mark a job as failed with timestamps and persist the change."""
    async with JobStore() as store:
        job = await store.get_job(job_id)
        if job:
            job.status = "failed"
            job.error = error_msg
            job.finishedAt = datetime.now(timezone.utc)
            job.modifiedAt = job.finishedAt
            await store.update_job(job)


def _resolve_job_timeout_seconds(default_timeout: int = 1800) -> int:
    """Resolve job timeout: settings.core > env GHSCI_JOB_TIMEOUT > default."""
    # Prefer explicit setting on core settings
    if hasattr(settings.core, "job_timeout_seconds"):
        try:
            return int(settings.core.job_timeout_seconds)  # type: ignore[attr-defined]
        except Exception:
            pass

    # Fallback to environment variable
    env_timeout = os.getenv("GHSCI_JOB_TIMEOUT")
    if env_timeout is not None:
        try:
            return int(env_timeout)
        except ValueError:
            pass

    # Default (30 minutes)
    return default_timeout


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
        indicator: Optional[str] = None,
    ) -> None:
        if not steps:
            raise ValueError("steps must be a non-empty list of step keys")
        self.job_id = job_id
        self.steps = steps
        self.step_index: int = -1
        self.indicator = indicator
        self.step_start_times: Dict[str, float] = {}  # Track when each step started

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

        # Log previous step duration if exists
        if self.step_index >= 0:
            prev_step = self.steps[self.step_index]
            if prev_step in self.step_start_times:
                duration = time.time() - self.step_start_times[prev_step]
                self.log(f"Step '{prev_step}' completed in {duration:.1f}s")

        self.step_index = idx
        total = len(self.steps)
        # Step-based fraction in [0,1]
        progress = (self.step_index + 1) / total

        # Record start time for new step
        self.step_start_times[step_key] = time.time()

        # Persist to DB and emit events
        async with JobStore() as store:
            job = await store.get_job(self.job_id)
            if job is None:
                return

            # TIMESTAMP MANAGEMENT: Set status to running when job starts executing
            if step_key == "initializing" and job.status == "queued":
                job.status = "running"
                job.startedAt = datetime.now(timezone.utc)

            # TIMESTAMP MANAGEMENT: Set status to completed when job completes
            elif step_key == "completed":
                job.status = "completed"
                job.finishedAt = datetime.now(timezone.utc)
            elif step_key == "failed":
                job.status = "failed"
                job.finishedAt = datetime.now(timezone.utc)

            # TIMESTAMP MANAGEMENT: Always update modifiedAt and progress
            job.modifiedAt = datetime.now(timezone.utc)
            job.progress = progress

            # JobStore will handle Path conversion automatically
            await store.update_job(job)

        # Log the step message if provided
        if message:
            self.log(message)

        # Publish status + progress events
        await event_bus.publish(
            JobEvent(
                type="status",
                job_id=self.job_id,
                indicator=self.indicator,
                data={
                    "step": step_key,
                    "step_number": self.step_index + 1,
                    "total_steps": total,
                    "message": message or "",
                },
            )
        )
        await event_bus.publish(
            JobEvent(
                type="progress",
                job_id=self.job_id,
                indicator=self.indicator,
                data={
                    "step": step_key,
                    "progress": progress,
                },
            )
        )

    def log(
        self,
        message: str,
        level: str = "info",
        context: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Append a human-readable log line with level and caller context.

        Format (timestamp added by write_log_line_sync):
        [LEVEL] module.func (file.py:line): message
        """
        try:
            # Derive caller context for helpful triage
            frame = inspect.currentframe()
            caller = frame.f_back if frame else None
            file_name = caller.f_code.co_filename.split("/")[-1] if caller else "?"
            line_no = caller.f_lineno if caller else 0

            prefix = f"[{level.upper()}] ({file_name}:{line_no}): "
            job_logs.append(self.job_id, prefix + message)
        except Exception as e:
            # If logging fails, don't fail the job
            print(f"Failed to write log for job {self.job_id}: {e}")


async def with_heartbeat(operation_name: str, coro_or_func, stepper, interval=30):
    """Wrap operation with periodic heartbeat logs.

    For sync functions, just calls them directly (no executor) to maintain thread safety.
    """
    start_time = time.time()

    async def heartbeat():
        while True:
            await asyncio.sleep(interval)
            elapsed = time.time() - start_time
            await stepper.log(
                f"{operation_name} still running ({elapsed:.0f}s elapsed)"
            )

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        if inspect.iscoroutine(coro_or_func):
            result = await coro_or_func
        else:
            # For sync functions, call directly (maintains thread safety for GDAL/rasterio)
            result = coro_or_func()
        return result
    finally:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass


async def execute_indicator_worker(
    job_id: str, indicator_id: str, request: RunIndicatorRequest
) -> None:
    """Background worker that executes an indicator job end-to-end."""

    JOB_TIMEOUT_SECONDS = _resolve_job_timeout_seconds()

    try:
        # Wrap entire execution in timeout
        await asyncio.wait_for(
            _execute_indicator_worker_impl(job_id, indicator_id, request),
            timeout=JOB_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        # Handle timeout as job failure
        error_msg = f"Job {job_id} timed out after {JOB_TIMEOUT_SECONDS} seconds"

        await _mark_job_failed(job_id, error_msg)

        await event_bus.publish(
            JobEvent(
                type="error",
                job_id=job_id,
                indicator=indicator_id,
                data={"error": error_msg},
            )
        )
        raise RuntimeError(error_msg)


async def _execute_indicator_worker_impl(
    job_id: str, indicator_id: str, request: RunIndicatorRequest
) -> None:
    """Internal implementation of indicator execution (extracted for timeout wrapping)."""

    # ✅ Start timing from the very beginning
    start_time = time.time()

    # Get schema first to build dynamic steps
    if indicator_id not in _INDICATORS:
        error_msg = f"Indicator '{indicator_id}' not found in registry"
        # We'll handle this error after creating a basic stepper
        schema = None
    else:
        schema = get_indicator_schema(indicator_id)

    # Build dynamic steps based on layers
    if schema and schema.input_layers:
        layer_steps = [f"loading_layer_{lname}" for lname in schema.input_layers.keys()]
        steps = (
            ["initializing"]
            + layer_steps
            + [
                "postprocessing",
                "computing_indicator",
                "saving_results",
                "completed",
                "failed",
            ]
        )
    else:
        # Fallback for unknown indicators
        steps = [
            "initializing",
            "loading_layers",
            "postprocessing",
            "computing_indicator",
            "saving_results",
            "completed",
            "failed",
        ]

    stepper = StepManager(job_id=job_id, steps=steps, indicator=indicator_id)

    try:
        await stepper.next_step("initializing", message="Starting job execution")

        # Job status and startedAt are now set in the next_step("initializing") call above

        # StepManager will emit status/progress for steps; avoid duplicate status publish here

        # Handle unknown indicator error
        if indicator_id not in _INDICATORS:
            error_msg = f"Indicator '{indicator_id}' not found in registry"
            await stepper.log(error_msg, level="error")

            # Mark job as failed using next_step to ensure consistent timestamp handling
            await stepper.next_step("failed", message=error_msg)

            # Update job with error details
            async with JobStore() as store:
                job = await store.get_job(job_id)
                if job:
                    job.error = error_msg
                    job.modifiedAt = datetime.now(timezone.utc)
                    await store.update_job(job)

            await event_bus.publish(
                JobEvent(
                    type="error",
                    job_id=job_id,
                    indicator=indicator_id,
                    data={"error": error_msg},
                )
            )
            return

        # Now safe to resolve schema and indicator function
        if schema is None:
            schema = get_indicator_schema(indicator_id)
        indicator_func = _INDICATORS[indicator_id][1]

        # Update StepManager with the extracted values
        stepper.indicator = indicator_id

        # Load layers with per-layer progress tracking
        loader_factory = LayerLoaderFactory()
        loaded_layers = {}

        for lname, spec in schema.input_layers.items():
            # Advance to this layer's step
            await stepper.next_step(
                f"loading_layer_{lname}", message=f"Loading {lname} layer"
            )

            try:
                source = request.layers.get(lname)
                if source is None:
                    raise ValueError(f"Missing layer source for '{lname}'")

                stepper.log(
                    f"Loading {lname} from {source.source_type}",
                    context={"layer": lname, "source_type": source.source_type},
                )

                # Use heartbeat for long-running operations
                start = time.time()
                layer_obj = await with_heartbeat(
                    f"Loading {lname} layer",
                    lambda: loader_factory.load_layer(spec, source),
                    stepper,
                    interval=30,
                )
                elapsed = time.time() - start
                loaded_layers[lname] = layer_obj

                stepper.log(
                    f"Loaded {lname} in {elapsed:.1f}s",
                    context={"layer": lname, "elapsed": elapsed},
                )

                # Diagnostics for street-network before postprocess: log node/edge counts
                try:
                    if lname == "street-network":
                        import networkx as nx  # type: ignore

                        if isinstance(layer_obj, nx.Graph):
                            stepper.log(
                                f"[diag] street-network pre-postprocess: nodes={layer_obj.number_of_nodes()}, edges={layer_obj.number_of_edges()}"
                            )
                except Exception:
                    pass

            except Exception as e:
                error_msg = f"Failed to load layer '{lname}': {e}"
                stepper.log(error_msg, level="error", context={"layer": lname})
                raise ValueError(error_msg) from e

        # Postprocess layers: validate/transform CRS and crop to region
        await stepper.next_step(
            "postprocessing", message="Postprocessing layers (CRS transform + crop)"
        )

        try:
            from ghsci.settings import settings
            from ghsci.spatial.processing.postprocess import postprocess_layers
            from ghsci.spatial.utils.crs_validation import _normalize_crs_string

            # Determine target CRS
            parameters = request.parameters or {}
            target_crs = parameters.get("processing_crs")

            if not target_crs:
                target_crs = settings.user.crs

            # Normalize CRS string
            target_crs = _normalize_crs_string(target_crs)

            stepper.log(f"Target CRS: {target_crs}")

            # Postprocess all layers
            loaded_layers = await postprocess_layers(
                loaded_layers,
                target_crs,
                settings.user.region,
                log_func=stepper.log,
            )

            stepper.log("Postprocessing completed successfully")

            # Diagnostics for street-network after postprocess: log node/edge counts
            try:
                sn = loaded_layers.get("street-network")
                if sn is not None:
                    import networkx as nx  # type: ignore

                    if isinstance(sn, nx.Graph):
                        stepper.log(
                            f"[diag] street-network post-postprocess: nodes={sn.number_of_nodes()}, edges={sn.number_of_edges()}"
                        )
            except Exception:
                pass

        except Exception as e:
            error_msg = f"Postprocessing failed: {e}"
            stepper.log(error_msg, level="error")
            raise ValueError(error_msg) from e

        # Compute indicator
        await stepper.next_step(
            "computing_indicator", message="Running indicator computation"
        )

        result = indicator_func(loaded_layers, **parameters)
        if inspect.isawaitable(result):
            result_obj = await result
        else:
            result_obj = result

        # Save outputs
        await stepper.next_step("saving_results", message="Saving outputs")

        # Try to derive a friendly location name from request.layers (e.g., service query.place)
        location_name: Optional[str] = None
        try:
            for _lname, src in (request.layers or {}).items():
                q = getattr(src, "query", None) or {}
                # query could be dict-like
                place = q.get("place") if isinstance(q, dict) else None
                if place:
                    # sanitize: lower-case, spaces -> underscores
                    location_name = str(place).strip().lower().replace(" ", "_")
                    break
        except Exception:
            location_name = None

        # If no location found in request layers, try to get it from the active project's config
        if not location_name:
            try:
                import yaml

                from ghsci.settings.loader import (
                    get_active_project_name,
                    get_projects_root,
                )

                project_name = get_active_project_name()
                print(f"🔍 JOB EXECUTION - Active project: '{project_name}'")
                if project_name:
                    projects_root = get_projects_root()
                    config_path = projects_root / project_name / "config.yaml"
                    print(f"📁 Project directory: {projects_root / project_name}")
                    print(f"📄 Config path: {config_path}")

                    if config_path.exists():
                        with open(config_path, "r") as f:
                            config = yaml.safe_load(f)
                            region_config = config.get("region", {})
                            # Try different region name fields in order of preference
                            region_name = (
                                region_config.get("name")
                                or region_config.get("place")
                                or region_config.get("file")
                            )
                            print(f"🌍 Region config: {region_config}")
                            print(f"📍 Region name: '{region_name}'")
                            if region_name:
                                location_name = sanitize_directory_name(region_name)
                                print(f"📂 Sanitized location: '{location_name}'")
            except Exception:
                pass

        rpm = ResultPathManager(location_name=location_name)
        out_dir = rpm.get_job_output_dir(job_id, indicator_id)
        print(f"📁 ResultPathManager output_dir: {rpm._output_dir}")
        print(f"📂 Final output directory: {out_dir}")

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
                            transform=Affine.from_gdal(
                                transform.c,
                                transform.a,
                                transform.b,
                                transform.f,
                                transform.d,
                                transform.e,
                            ),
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

        # Handle NetworkX graphs (save edges as GeoParquet using OSMnx utilities) before JSON fallback
        if not saved_any:
            try:
                import geopandas as gpd  # type: ignore
                import networkx as nx  # type: ignore
                import osmnx as ox  # Import OSMnx for graph_to_gdfs
                from shapely.geometry import (  # Keep for potential fallbacks, but less needed now
                    LineString,
                )

                stepper.log(
                    f"Checking if result_obj is NetworkX graph. Type: {type(result_obj)}"
                )

                if isinstance(
                    result_obj, (nx.MultiGraph, nx.MultiDiGraph)
                ):  # Narrow to OSMnx-compatible types
                    stepper.log(
                        "✅ Detected NetworkX MultiGraph, attempting to save edges using OSMnx utilities"
                    )

                    try:
                        # Reuse OSMnx's graph_to_gdfs for edges only (handles coordinates, geometries, attributes automatically)
                        edges_gdf = ox.graph_to_gdfs(result_obj, nodes=False, edges=True)  # type: ignore[union-attr]

                        # Ensure CRS is set (OSMnx defaults to EPSG:4326, but explicit for safety)
                        if edges_gdf.crs is None:
                            edges_gdf.set_crs("EPSG:4326", inplace=True)

                        stepper.log(
                            f"OSMnx conversion: Created GeoDataFrame with {len(edges_gdf)} edges"
                        )

                        # Serialize attributes for Parquet compatibility (stringify non-geometry columns)
                        # Exclude 'geometry' column from stringification
                        non_geom_cols = [
                            col for col in edges_gdf.columns if col != "geometry"
                        ]

                        # Define stringify once outside loop
                        def stringify(val):
                            if isinstance(val, (list, tuple)):
                                return ",".join(str(v) for v in val)
                            return str(val) if val is not None else None

                        for col in non_geom_cols:
                            edges_gdf[col] = edges_gdf[col].apply(stringify)

                        # Validate and drop invalid geometries (optional, but ensures clean Parquet)
                        edges_gdf = edges_gdf[edges_gdf.geometry.is_valid]
                        if len(edges_gdf) == 0:
                            stepper.log(
                                "No valid edges after geometry validation",
                                level="warning",
                            )
                        else:
                            edges_parquet_path = out_dir / "edges.parquet"
                            # Save edges to GeoParquet
                            edges_gdf.to_parquet(edges_parquet_path)
                            outputs["edges_parquet"] = str(edges_parquet_path)

                            saved_any = True
                            stepper.log(
                                f"NetworkX graph edges saved as GeoParquet with {len(edges_gdf)} valid edges"
                            )

                    except ImportError as e:
                        # Fallback if OSMnx not available (use manual NetworkX if needed, but log)
                        stepper.log(
                            f"OSMnx import failed: {e}. Falling back to JSON.",
                            level="warning",
                        )
                    except Exception as e:
                        # Catch conversion errors (e.g., missing coordinates in nodes)
                        import traceback

                        stepper.log(f"OSMnx graph_to_gdfs failed: {e}", level="error")
                        stepper.log(
                            f"Traceback: {traceback.format_exc()}", level="error"
                        )
                        # Proceed to JSON fallback

            except ImportError:
                # NetworkX/OSMnx not installed; proceed to next fallback
                pass

        if not saved_any:
            # As a last resort, JSON dump (small results only)
            import json

            import networkx as nx  # Ensure available for serialization

            json_path = out_dir / "result.json"
            try:
                with open(json_path, "w") as f:
                    if isinstance(
                        result_obj,
                        (nx.Graph, nx.DiGraph, nx.MultiGraph, nx.MultiDiGraph),
                    ):
                        # Use NetworkX JSON serialization
                        graph_data = nx.node_link_data(result_obj)
                        json.dump(graph_data, f)
                    elif hasattr(result_obj, "to_dict"):
                        json.dump(result_obj.to_dict(), f)
                    else:
                        json.dump({"result": str(result_obj)}, f)
                outputs["json"] = str(json_path)
                saved_any = True
            except Exception as e:
                stepper.log(f"Failed to serialize result: {e}", level="error")

        # CRITICAL FIX: Ensure at least one output format was saved
        if not saved_any:
            error_msg = "Failed to save result in any supported format"
            stepper.log(error_msg, level="error")
            raise RuntimeError(error_msg)

        # Update job outputs and complete
        # JobStore will handle Path conversion automatically
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.outputs = outputs
                job.modifiedAt = datetime.now(timezone.utc)
                await store.update_job(job)

        # ✅ Calculate total execution time (includes layer loading)
        execution_time = time.time() - start_time
        stepper.log(
            f"Job completed successfully in {execution_time:.2f} seconds",
            context={"execution_time": execution_time},
        )

        await stepper.next_step("completed", message="Job completed successfully")
        await event_bus.publish(
            JobEvent(
                type="complete",
                job_id=job_id,
                indicator=indicator_id,
                data={"outputs": outputs, "execution_time": execution_time},
            )
        )

    except Exception as e:
        # On any failure, mark job failed and emit error event
        import traceback

        err_msg = f"Job failed: {e}"
        stepper.log(err_msg, level="error")

        # Write full traceback to a separate .trace file next to the job log
        try:
            from ghsci.api.services import job_logs as _job_logs

            log_file = _job_logs.path(job_id)
            if log_file:
                trace_file = log_file.with_suffix(".trace")
                trace_file.write_text(traceback.format_exc())
        except Exception:
            # Never fail the job due to trace writing issues
            pass

        # Mark job as failed using next_step to ensure consistent timestamp handling
        await stepper.next_step("failed", message=err_msg)

        # Update job with error details
        async with JobStore() as store:
            job = await store.get_job(job_id)
            if job:
                job.error = str(e)
                job.modifiedAt = datetime.now(timezone.utc)
                await store.update_job(job)
        await event_bus.publish(
            JobEvent(
                type="error",
                job_id=job_id,
                indicator=indicator_id,
                data={"error": str(e)},
            )
        )
