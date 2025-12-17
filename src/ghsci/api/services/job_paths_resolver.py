from __future__ import annotations

from ghsci.api.services.jobs_store import JobStore
from ghsci.api.services.run_store import RunStore
from ghsci.utils.paths import JobPaths, compute_job_paths


async def resolve_job_paths_from_job_id(job_id: str) -> JobPaths:
    """Resolve canonical job paths from a job_id (no path duplication).

    This centralizes the orchestration:
      job_id -> jobs.context.run_id -> runs.context -> compute_job_paths(...)
    """
    async with JobStore() as store:
        job = await store.get_job(job_id)
        if not job:
            raise ValueError(f"Job {job_id} not found")

    ctx = getattr(job, "context", None) or {}
    if not isinstance(ctx, dict):
        raise ValueError(f"Job {job_id} has invalid context")

    run_id = str(ctx.get("run_id") or "").strip()
    if not run_id:
        raise ValueError(f"Job {job_id} is missing context.run_id")

    run_ctx = RunStore().get_run_context(run_id)
    return compute_job_paths(
        run_context=run_ctx, indicator_id=job.indicator_id, job_id=job_id
    )
