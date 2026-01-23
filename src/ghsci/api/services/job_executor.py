"""Job execution helpers: step-based progress and result path management.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from ghsci.api.models import DataType, LayerSource, OutputArtifact
from ghsci.api.services.artifact_loader import load_computed_object, materialize_outputs
from ghsci.api.services.indicator_layer_loading import (
    load_indicator_layers_with_progress,
)
from ghsci.api.services.job_status import emit_job_update, update_job_record
from ghsci.api.services.run_store import RunStore, TaskRow
from ghsci.api.services.step_manager import StepManager
from ghsci.cache.artifacts import save_geodataframe_to_geoparquet
from ghsci.settings.core_config import CoreConfig
from ghsci.spatial.indicators.context import build_indicator_context
from ghsci.spatial.indicators.registry import (
    get_indicator_function,
    get_indicator_schema,
    validate_indicator_parameters,
)
from ghsci.spatial.layers.io import write_job_outputs
from ghsci.utils.paths import compute_job_paths

logger = logging.getLogger(__name__)

# NOTE: region_name is passed explicitly from the run submission snapshot (runs.context).
# Execution must not read config.yaml or rely on global active-project settings.


async def _mark_job_failed(
    job_id: str, error_msg: str, *, indicator_id: Optional[str] = None
) -> None:
    """Mark a job as failed with timestamps and persist the change."""
    job = await update_job_record(
        job_id,
        status="failed",
        indicator_id=indicator_id,
        error=error_msg,
    )
    if job:
        await emit_job_update(
            job,
            job_id=job_id,
            indicator_id=indicator_id,
            step="failed",
            message=error_msg,
            error=error_msg,
        )


async def execute_indicator_worker(job_id: str, indicator_id: str) -> None:
    """Background worker that executes an indicator job end-to-end."""

    job_timeout_seconds = CoreConfig().job_executor_timeout

    try:
        # Wrap entire execution in timeout
        await asyncio.wait_for(
            _execute_indicator_job(job_id, indicator_id),
            timeout=job_timeout_seconds,
        )
    except asyncio.TimeoutError:
        # Handle timeout as job failure
        error_msg = f"Job {job_id} timed out after {job_timeout_seconds} seconds"

        await _mark_job_failed(job_id, error_msg, indicator_id=indicator_id)

        raise RuntimeError(error_msg)


def _load_prerequisite_computed_objects(
    *, store: RunStore, task: TaskRow
) -> Dict[str, Any]:
    computed: Dict[str, Any] = {}
    dep_tasks = store.get_tasks_by_ids(task.depends_on or [])
    for dep in dep_tasks:
        dep_artifact = store.get_artifact(dep.cache_key)
        if dep_artifact is None:
            raise RuntimeError(
                f"Missing artifact for prerequisite {dep.indicator_id} (cache_key={dep.cache_key})"
            )
        computed[dep.indicator_id] = load_computed_object(
            outputs=dep_artifact.outputs, pointer=dep_artifact.pointer
        )
    return computed


def _hydrate_layer_sources(*, raw_layers: Any) -> Dict[str, LayerSource]:
    """Re-hydrate LayerSource objects from JSON-able dicts stored in tasks.spec."""
    layers: Dict[str, LayerSource] = {}
    for lname, val in (raw_layers or {}).items():
        if isinstance(val, LayerSource):
            layers[lname] = val
        elif isinstance(val, dict):
            layers[lname] = LayerSource.model_validate(val)
        else:
            raise ValueError(
                f"Invalid layer source for '{lname}' in task spec (expected object/dict, got {type(val).__name__})"
            )
    return layers


def _copy_job_outputs_to_artifact_dir(
    *, outputs: List[OutputArtifact], artifact_dir: Path
) -> List[OutputArtifact]:
    """Copy job output artifacts into artifact_dir (best-effort) and return updated artifacts."""
    artifact_dir.mkdir(parents=True, exist_ok=True)
    out: List[OutputArtifact] = []
    for a in outputs or []:
        src = str(getattr(a, "path", "") or "")
        if not src:
            continue
        src_path = Path(src)
        if not src_path.exists():
            continue
        dst_path = artifact_dir / src_path.name
        shutil.copy2(src_path, dst_path)
        out.append(a.model_copy(update={"path": str(dst_path)}))
    return out


def _record_artifact_for_task(
    *,
    store: RunStore,
    task: TaskRow,
    indicator_id: str,
    result: Any,
    job_outputs: List[OutputArtifact],
    kind: DataType,
) -> None:
    """
    Record durable artifact outputs for this task.

    - Copies job outputs into `<cache>/indicators/<cache_key>` and stores those paths in artifacts.outputs.
    - For GeoDataFrame results, writes a stable GeoParquet artifact into artifact_dir and stores a pointer.
    """
    pointer: Optional[dict] = None
    # IMPORTANT: avoid get_settings() (loads config.yaml). Execution should not depend on global active-project.
    artifact_dir = CoreConfig().cache.disk.dir / "indicators" / task.cache_key
    artifact_dir.mkdir(parents=True, exist_ok=True)

    try:
        artifact_outputs = _copy_job_outputs_to_artifact_dir(
            outputs=job_outputs or [], artifact_dir=artifact_dir
        )
    except Exception:
        logger.warning(
            "Non-fatal: failed to copy job outputs into artifact dir (cache_key=%s, dir=%s, indicator_id=%s)",
            task.cache_key,
            artifact_dir,
            indicator_id,
            exc_info=True,
        )
        artifact_outputs = list(job_outputs or [])

    # GeoDataFrame: write stable artifact + pointer (durable; does not depend on job output dirs)
    try:
        import geopandas as gpd  # type: ignore

        if isinstance(result, gpd.GeoDataFrame):
            artifact_path = Path(artifact_dir) / "data.parquet"
            pointer = save_geodataframe_to_geoparquet(result, artifact_path)
            if artifact_path.exists():
                # Prefer one stable parquet artifact for caching (ignore any copied parquet output)
                artifact_outputs = [
                    a
                    for a in artifact_outputs
                    if str(getattr(a, "format", "")) != "parquet"
                ]
                artifact_outputs.append(
                    OutputArtifact(
                        kind=kind,
                        format="parquet",
                        ext="parquet",
                        path=str(artifact_path),
                        mime=None,
                        metadata={},
                    )
                )
    except Exception:
        logger.warning(
            "Non-fatal: failed to write GeoParquet artifact pointer (cache_key=%s, dir=%s, indicator_id=%s)",
            task.cache_key,
            artifact_dir,
            indicator_id,
            exc_info=True,
        )
        pointer = None

    try:
        store.record_artifact(
            artifact_id=str(uuid.uuid4()),
            cache_key=task.cache_key,
            indicator_id=indicator_id,
            outputs=artifact_outputs or (job_outputs or []),
            pointer=pointer,
            metadata=None,
        )
    except Exception:
        # UNIQUE(cache_key) conflict: update existing artifact to refresh stale paths.
        try:
            store.update_artifact_by_cache_key(
                cache_key=task.cache_key,
                outputs=artifact_outputs or (job_outputs or []),
                pointer=pointer,
                metadata=None,
            )
        except Exception:
            logger.warning(
                "Non-fatal: failed to record/update artifact (cache_key=%s, indicator_id=%s)",
                task.cache_key,
                indicator_id,
                exc_info=True,
            )


def _determine_target_crs(
    parameters: Dict[str, Any] | None, *, default_crs: Optional[str]
) -> Optional[str]:
    """Compute the target CRS from request parameters and a default."""
    from ghsci.spatial.utils.crs_validation import get_processing_crs_from_params

    return get_processing_crs_from_params(parameters, default_crs=default_crs)


def _reproject_loaded_layers(
    loaded_layers: Dict[str, Dict[str, Any]], target_crs: str
) -> None:
    """Best-effort reprojection of loaded layers to the target CRS."""
    if not target_crs:
        return

    for iid in loaded_layers:
        for lname, layer_obj in loaded_layers[iid].items():
            try:
                if hasattr(layer_obj, "crs") and hasattr(layer_obj, "to_crs"):
                    current_crs = getattr(layer_obj, "crs", None)
                    if current_crs and str(current_crs) != str(target_crs):
                        layer_obj = layer_obj.to_crs(target_crs)
                        loaded_layers[iid][lname] = layer_obj
            except Exception:
                # best effort; continue (log traceback for debuggability)
                logger.warning(
                    "Non-fatal: failed to reproject layer %s:%s to %s",
                    iid,
                    lname,
                    target_crs,
                    exc_info=True,
                )


async def _execute_indicator_job(job_id: str, indicator_id: str) -> None:
    """Internal implementation of indicator execution (DAG-only)."""

    store = RunStore()
    task_row = store.get_task_by_job_id(job_id)
    if task_row is not None:
        await _execute_single_task_job(
            job_id=job_id, indicator_id=indicator_id, task=task_row
        )
        return
    await _mark_job_failed(
        job_id, "Missing DAG task metadata for job", indicator_id=indicator_id
    )
    return


async def _execute_single_task_job(
    *, job_id: str, indicator_id: str, task: TaskRow
) -> None:
    """
    Execute exactly one indicator for a DAG task job.
    - If artifact exists for task.cache_key: fast-complete by materializing outputs.
    - Else: load prereq artifacts into `_computed`, compute, save outputs, and register artifact.
    """
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    store = RunStore()

    run_ctx = store.get_run_context(task.run_id)
    cfg = run_ctx.get("user_config")
    if not isinstance(cfg, dict):
        raise RuntimeError(f"Run context missing user_config for run_id={task.run_id}")
    paths = compute_job_paths(
        run_context=run_ctx, indicator_id=indicator_id, job_id=job_id
    )

    schema = get_indicator_schema(indicator_id)
    kind = getattr(schema, "output_type", None)
    if kind is None:
        raise RuntimeError(f"Indicator schema missing output_type for {indicator_id}")
    input_layers = schema.input_layers or {}
    steps = (
        ["initializing"]
        + [f"loading_layer_{indicator_id}_{lname}" for lname in input_layers.keys()]
        + [
            f"computing_indicator_{indicator_id}",
            "saving_results",
            "completed",
            "failed",
        ]
    )
    stepper = StepManager(
        job_id=job_id, steps=steps, indicator=indicator_id, log_path=paths.log_path
    )

    try:
        await stepper.next_step("initializing", message="Starting job execution")
        # Mark task running (jobs are the source of truth; we mirror status for DAG metadata)
        store.set_task_status_from_job(
            job_id=job_id, status="running", started_at=now_naive
        )

        artifact = store.get_artifact(task.cache_key)
        if artifact is not None:
            try:
                outputs = materialize_outputs(
                    outputs=artifact.outputs, dest_dir=paths.job_dir
                )
                await update_job_record(
                    job_id, indicator_id=indicator_id, outputs=outputs
                )
                await stepper.next_step(
                    "saving_results", message="Reused cached artifact outputs"
                )
                await stepper.next_step(
                    "completed", message="Job completed (cache hit)"
                )
                store.set_task_status_from_job(
                    job_id=job_id,
                    status="completed",
                    finished_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
                return
            except Exception as e:
                logger.warning(
                    "Non-fatal: failed to materialize cached artifact outputs (job_id=%s, indicator_id=%s, cache_key=%s)",
                    job_id,
                    indicator_id,
                    task.cache_key,
                    exc_info=True,
                )
                stepper.log(
                    f"Cache hit but failed to materialize outputs; recomputing. Error: {e}",
                    level="warning",
                )

        # Load prerequisites from artifacts into `_computed`
        computed = _load_prerequisite_computed_objects(store=store, task=task)

        # Load layers for this indicator
        layers_raw = (task.spec or {}).get("layers") or {}
        layers = _hydrate_layer_sources(raw_layers=layers_raw)

        loaded = await load_indicator_layers_with_progress(
            indicator_id=indicator_id,
            layers=layers,
            run_context=run_ctx,
            stepper=stepper,
        )
        loaded_layers: Dict[str, Dict[str, Any]] = {indicator_id: loaded}

        await stepper.next_step(
            f"computing_indicator_{indicator_id}",
            message=f"Running indicator {indicator_id}",
        )

        func = get_indicator_function(indicator_id)
        layer_handles = dict(loaded_layers.get(indicator_id, {}))

        # Optional: inject sample points from the run snapshot config.
        # IMPORTANT: use runs.context (run_ctx["user_config"]) only; do not read config.yaml.
        sample_points_spec = cfg.get("sample_points")
        sample_points = None
        if isinstance(sample_points_spec, dict) and sample_points_spec:
            from ghsci.spatial.indicators.io import load_sample_points

            sample_points = load_sample_points(sample_points_spec, run_context=run_ctx)

        # Build runtime context (DuckDB connections, prereqs, scratch dirs).
        artifact_dir = CoreConfig().cache.disk.dir / "indicators" / task.cache_key
        artifact_dir.mkdir(parents=True, exist_ok=True)
        work_dir = paths.job_dir / "_work"
        work_dir.mkdir(parents=True, exist_ok=True)
        ctx = None
        try:
            ctx = build_indicator_context(
                job_id=job_id,
                indicator_id=indicator_id,
                cache_key=task.cache_key,
                run_context=run_ctx,
                artifacts_dir=artifact_dir,
                work_dir=work_dir,
                prereqs=computed,
                sample_points=sample_points,
            )
            indicator_params = (task.spec or {}).get("parameters") or {}
            validated_params = validate_indicator_parameters(
                indicator_id, indicator_params, schema=schema
            )
            result = func(layer_handles, ctx, **validated_params)
            if inspect.isawaitable(result):
                result = await result
        finally:
            if ctx is not None:
                ctx.close()

        outputs = write_job_outputs(
            data=result,
            dest_dir=paths.job_dir,
            basename=indicator_id,
            kind=kind,
            overwrite=True,
            prefer_cog=True,
        )
        await update_job_record(job_id, indicator_id=indicator_id, outputs=outputs)
        _record_artifact_for_task(
            store=store,
            task=task,
            indicator_id=indicator_id,
            result=result,
            job_outputs=outputs,
            kind=kind,
        )

        await stepper.next_step("saving_results", message="Saved outputs")
        await stepper.next_step("completed", message="Job completed successfully")
        store.set_task_status_from_job(
            job_id=job_id,
            status="completed",
            finished_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )

    except asyncio.CancelledError:
        # Ensure task + job reflect cancellation (CancelledError may not be an Exception in modern Python).
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        try:
            store.set_task_status_from_job(
                job_id=job_id,
                status="cancelled",
                finished_at=now_naive,
                error="Job cancelled",
            )
        except Exception:
            logger.debug(
                "Non-fatal: failed to mark task cancelled in RunStore (job_id=%s)",
                job_id,
                exc_info=True,
            )
        try:
            await update_job_record(
                job_id,
                status="cancelled",
                indicator_id=indicator_id,
                error="Job cancelled",
            )
        except Exception:
            logger.debug(
                "Non-fatal: failed to mark job cancelled in jobs table (job_id=%s)",
                job_id,
                exc_info=True,
            )

        try:
            await stepper.next_step(
                "failed",
                message="Job cancelled",
                status_override="cancelled",
                error="Job cancelled",
            )
        except Exception:
            logger.debug(
                "Non-fatal: failed to emit cancelled step update (job_id=%s)",
                job_id,
                exc_info=True,
            )
        raise

    except Exception as e:
        err_msg = f"Job failed: {e}"
        try:
            store.set_task_status_from_job(
                job_id=job_id,
                status="failed",
                finished_at=datetime.now(timezone.utc).replace(tzinfo=None),
                error=err_msg,
            )
        except Exception:
            logger.warning(
                "Non-fatal: failed to mark task failed in RunStore (job_id=%s)",
                job_id,
                exc_info=True,
            )
        await stepper.next_step("failed", message=err_msg, error=err_msg)
        raise
