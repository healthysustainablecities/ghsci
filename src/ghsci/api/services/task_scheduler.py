from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional, Set

from ghsci.api.models import RunIndicatorRequest
from ghsci.api.services.job_runner import job_runner
from ghsci.api.services.job_status import emit_job_update, update_job_record
from ghsci.api.services.run_store import RunStore, TaskRow
from ghsci.settings.core_config import CoreConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SchedulerConfig:
    enabled: bool = True
    interval_seconds: float = 1.0
    batch_size: int = 10


class TaskScheduler:
    """Global in-process scheduler: claims ready tasks and enqueues them."""

    def __init__(self, *, config: Optional[SchedulerConfig] = None) -> None:
        self.store = RunStore()
        # CoreConfig is env-driven; avoid get_settings() (loads config.yaml).
        core = CoreConfig()
        self.config = config or SchedulerConfig(
            enabled=bool(getattr(core, "scheduler_enabled", True)),
            interval_seconds=float(getattr(core, "scheduler_interval_seconds", 1.0)),
            batch_size=int(getattr(core, "scheduler_batch_size", 10)),
        )
        self._task: Optional[asyncio.Task] = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop.clear()
        if not self.config.enabled:
            logger.info("TaskScheduler disabled by config")
            return
        self._task = asyncio.create_task(self._run_loop(), name="task-scheduler")
        logger.info(
            "TaskScheduler started interval=%.2fs batch=%d",
            self.config.interval_seconds,
            self.config.batch_size,
        )

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _run_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception:
                logger.exception("TaskScheduler tick failed")
            await asyncio.sleep(self.config.interval_seconds)

    async def _tick(self) -> None:
        # Consider both queued and already-enqueued tasks for failure propagation.
        # (If a prerequisite fails after a dependent was enqueued, we should cancel/block it.)
        candidates = self.store.list_tasks_by_statuses(
            statuses=["queued", "enqueued"], limit=self.config.batch_size * 10
        )
        if not candidates:
            return

        # Determine readiness in Python (Stage 1). Claim atomically afterwards.
        dep_ids: Set[str] = set()
        for t in candidates:
            dep_ids.update(t.depends_on or [])
        dep_status = self.store.get_task_statuses(dep_ids)

        ready: List[TaskRow] = []
        failed_like = {"failed", "cancelled", "blocked_failed"}
        for t in candidates:
            deps = t.depends_on or []
            if not deps:
                if t.status == "queued":
                    ready.append(t)
                continue
            # Failure propagation: if any dependency is terminal-failed, mark this task blocked.
            failed_deps = [d for d in deps if dep_status.get(d) in failed_like]
            if failed_deps:
                error = f"Blocked: dependency task(s) failed/cancelled: {', '.join(failed_deps)}"
                self.store.mark_blocked_failed(
                    task_id=t.task_id,
                    error=error,
                )
                # Also fail the job record so it doesn't stay queued forever.
                try:
                    job = await update_job_record(
                        t.job_id,
                        status="failed",
                        indicator_id=t.indicator_id,
                        error=error,
                    )
                    if job is not None:
                        await emit_job_update(
                            job,
                            job_id=t.job_id,
                            indicator_id=t.indicator_id,
                            step="blocked_failed",
                            message=error,
                            error=error,
                        )
                except Exception:
                    pass
                # Best-effort cancel if it was already enqueued.
                if t.status == "enqueued":
                    try:
                        await job_runner.cancel_job(t.job_id)
                    except Exception:
                        pass
                continue

            # Guard: if a dependency is missing, treat as blocked (data integrity issue)
            missing_deps = [d for d in deps if d not in dep_status]
            if missing_deps:
                error = (
                    f"Blocked: missing dependency task(s): {', '.join(missing_deps)}"
                )
                self.store.mark_blocked_failed(
                    task_id=t.task_id,
                    error=error,
                )
                try:
                    job = await update_job_record(
                        t.job_id,
                        status="failed",
                        indicator_id=t.indicator_id,
                        error=error,
                    )
                    if job is not None:
                        await emit_job_update(
                            job,
                            job_id=t.job_id,
                            indicator_id=t.indicator_id,
                            step="blocked_failed",
                            message=error,
                            error=error,
                        )
                except Exception:
                    pass
                if t.status == "enqueued":
                    try:
                        await job_runner.cancel_job(t.job_id)
                    except Exception:
                        pass
                continue

            if t.status == "queued" and all(
                dep_status.get(d) == "completed" for d in deps
            ):
                ready.append(t)

        if not ready:
            return

        claimed_ids = self.store.claim_tasks(
            [t.task_id for t in ready[: self.config.batch_size]]
        )
        if not claimed_ids:
            return
        claimed = [t for t in ready if t.task_id in set(claimed_ids)]

        for t in claimed:
            # Build request_dict for executor. Executor uses tasks/spec primarily.
            spec = t.spec or {}
            try:
                req = RunIndicatorRequest(
                    parameters=spec.get("parameters") or {},
                    layers=spec.get("layers") or {},
                    allow_duplicate=True,
                    prerequisites=None,
                )
            except Exception as e:
                # Spec is malformed (e.g., serialized LayerSource as string).
                # Fail fast and avoid crashing the scheduler loop.
                error = f"Invalid task spec for enqueue: {e}"
                logger.warning(
                    "Invalid task spec %s job_id=%s indicator=%s: %s",
                    t.task_id,
                    t.job_id,
                    t.indicator_id,
                    e,
                )
                try:
                    self.store.set_task_status(
                        task_id=t.task_id,
                        status="failed",
                        finished_at=datetime.now(timezone.utc).replace(tzinfo=None),
                        error=error,
                    )
                except Exception:
                    pass
                try:
                    job = await update_job_record(
                        t.job_id,
                        status="failed",
                        indicator_id=t.indicator_id,
                        error=error,
                    )
                    if job is not None:
                        await emit_job_update(
                            job,
                            job_id=t.job_id,
                            indicator_id=t.indicator_id,
                            step="failed",
                            message=error,
                            error=error,
                        )
                except Exception:
                    pass
                continue
            try:
                await job_runner.enqueue(t.job_id, t.indicator_id, req.model_dump())
            except Exception as e:
                # Revert to queued so scheduler can retry (Stage 1)
                logger.warning(
                    "Failed to enqueue task %s job_id=%s indicator=%s: %s",
                    t.task_id,
                    t.job_id,
                    t.indicator_id,
                    e,
                )
                self.store.set_task_status(
                    task_id=t.task_id, status="queued", error=str(e)
                )
