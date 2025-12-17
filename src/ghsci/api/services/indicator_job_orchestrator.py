from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Dict

from ghsci.api.models import RunIndicatorRequest
from ghsci.api.services.indicator_run_planner import plan_run
from ghsci.api.services.jobs_service import JobsService
from ghsci.api.services.run_store import RunStore


def _stable_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _hash_str(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SubmitRunResult:
    run_id: str
    jobs: Dict[str, str]  # indicator_id -> job_id
    target_job_id: str


class IndicatorJobOrchestrator:
    """
    Stage 1 orchestrator: creates run/tasks and per-indicator jobs, but does NOT enqueue.

    Enqueue is owned by the global scheduler loop.
    """

    def __init__(self) -> None:
        self.store = RunStore()
        self.jobs_service = JobsService()
        self._logger = logging.getLogger(__name__)

    def _build_run_key(
        self, indicator_id: str, request: RunIndicatorRequest, context: Dict[str, Any]
    ) -> str:
        payload = {
            "indicator_id": indicator_id,
            "request": request.model_dump(),
            "context": context,
        }
        return _hash_str(_stable_json(payload))

    async def submit_run(
        self,
        *,
        indicator_id: str,
        request: RunIndicatorRequest,
        project_id: str,
        run_context: Dict[str, Any],
        allow_duplicate: bool,
    ) -> SubmitRunResult:
        # run_context is snapshotted at submission time (full UserConfig),
        # so we must not read config.yaml or global settings here.
        base_run_key = self._build_run_key(indicator_id, request, run_context)

        run_id = str(uuid.uuid4())
        # If duplicates are allowed, we must avoid unique constraint collisions on (project_id, run_key).
        run_key = base_run_key if not allow_duplicate else f"{base_run_key}:{run_id}"
        run_id, _created = self.store.create_or_get_run(
            run_id=run_id,
            project_id=project_id,
            requested_indicator_id=indicator_id,
            run_key=run_key,
            allow_duplicate=bool(allow_duplicate),
            context=run_context,
        )

        # Idempotency: for allow_duplicate=False, a matching run_key should reuse the existing run
        # and return its already-created jobs/tasks instead of creating duplicates.
        if not allow_duplicate and not _created:
            existing_tasks = self.store.list_tasks_for_run(run_id)
            if existing_tasks:
                jobs = {t.indicator_id: t.job_id for t in existing_tasks}
                target_job_id = jobs.get(indicator_id)
                if not target_job_id:
                    # Data integrity issue: run exists but missing requested indicator task.
                    raise RuntimeError(
                        f"Run {run_id} exists but has no task/job for requested indicator '{indicator_id}'"
                    )
                self._logger.info(
                    "Reusing existing run_id=%s for indicator=%s (jobs=%d)",
                    run_id,
                    indicator_id,
                    len(jobs),
                )
                return SubmitRunResult(
                    run_id=run_id, jobs=jobs, target_job_id=target_job_id
                )

        plan = plan_run(indicator_id, request, context=run_context)

        # Create tasks/jobs in topo order (prereqs first)
        task_ids: Dict[str, str] = {}
        jobs: Dict[str, str] = {}

        cfg = run_context.get("user_config") or {}
        region = cfg.get("region") or {}
        region_name = (region.get("name") or "").strip()
        if not region_name:
            raise RuntimeError(
                "Run context is missing required user_config.region.name"
            )

        for iid in plan.order:
            planned = plan.tasks[iid]
            # Map prereq indicator ids to their task_ids
            depends_on_task_ids = [
                task_ids[p] for p in planned.prerequisites if p in task_ids
            ]

            # Create a fresh job record without enqueueing; caching handled by artifacts.
            per_indicator_request = RunIndicatorRequest(
                parameters=planned.spec.get("parameters") or {},
                layers=planned.spec.get("layers") or {},
                allow_duplicate=True,
                prerequisites=None,
            )

            job_context = {
                "project_id": project_id,
                "run_id": run_id,
                "crs": cfg.get("crs"),
                "region": region,
            }

            job_id = await self.jobs_service.create_job_record(
                iid,
                per_indicator_request,
                project_id=project_id,
                context=job_context,
                run_context=run_context,
            )

            task_id = str(uuid.uuid4())
            self.store.create_task(
                task_id=task_id,
                run_id=run_id,
                indicator_id=iid,
                job_id=job_id,
                cache_key=planned.cache_key,
                depends_on_task_ids=depends_on_task_ids,
                spec_version=1,
                spec=planned.spec,
            )

            task_ids[iid] = task_id
            jobs[iid] = job_id

        target_job_id = jobs[indicator_id]
        return SubmitRunResult(run_id=run_id, jobs=jobs, target_job_id=target_job_id)
