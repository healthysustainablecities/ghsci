from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

from ghsci.api.models import RunIndicatorRequest
from ghsci.api.services.job_executor import execute_indicator_worker
from ghsci.settings.core_config import CoreConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Job:
    job_id: str
    indicator_id: str
    request_dict: Dict[str, Any]


class JobRunner:
    """
    Robust in-process async job runner with a worker pool and safe shutdown.

    Invariants:
        - `_queue` owns all pending work; jobs are enqueued only while the runner is active.
        - `_running` contains tasks currently executing; entries are added/removed while holding `_lock`.
        - `_pre_cancelled` stores job IDs cancelled before a worker started them and is cleared on shutdown/start.
    """

    def __init__(
        self, *, concurrency: Optional[int] = None, allow_duplicate_ids: bool = False
    ) -> None:
        # CoreConfig is env-driven; avoid get_settings() (loads config.yaml).
        core = CoreConfig()
        queue_max = getattr(core, "job_queue_maxsize", 1000)
        self._queue: asyncio.Queue[_Job] = asyncio.Queue(maxsize=queue_max)

        # Worker/task lifecycle
        self._workers: List[asyncio.Task] = []
        self._lock: asyncio.Lock = asyncio.Lock()
        self._active: bool = False
        self._stopping: asyncio.Event = asyncio.Event()  # set when stop() is requested

        # Running/queued bookkeeping
        self._running: Dict[str, asyncio.Task] = {}
        self._pre_cancelled: Set[str] = set()

        # Config
        inferred = getattr(core, "job_runner_concurrency", 1)
        self._concurrency: int = int(concurrency or inferred or 1)
        self._allow_duplicates = bool(allow_duplicate_ids)
        self._stop_timeout: float = float(getattr(core, "job_runner_timeout", 10.0))

    # ---------------------------
    # Lifecycle
    # ---------------------------

    async def start(self) -> None:
        """Start N worker tasks. Safe to call multiple times; no-ops if already active."""
        async with self._lock:
            if self._active:
                # Already started (or starting)
                return
            self._stopping.clear()
            self._pre_cancelled.clear()
            self._active = True
            self._workers = [
                asyncio.create_task(self._worker(wid), name=f"job-worker-{wid}")
                for wid in range(self._concurrency)
            ]
            logger.info("Job runner started with %d worker(s)", self._concurrency)

    async def stop(self, *, drain: bool = False, cancel_running: bool = False) -> None:
        """
        Stop workers.

        Args:
            drain: If True, process all queued work before stopping (no new enqueues accepted).
            cancel_running: If True, cancel currently running job tasks during shutdown.
        """
        async with self._lock:
            if not self._active:
                return
            self._active = False
            self._stopping.set()
            workers_snapshot = list(self._workers)
            running_snapshot = list(self._running.values())

        logger.info(
            "Stopping job runner: drain=%s cancel_running=%s queued=%d running=%d",
            drain,
            cancel_running,
            self._queue.qsize(),
            len(running_snapshot),
        )

        if drain:
            try:
                await asyncio.wait_for(self._queue.join(), timeout=self._stop_timeout)
            except asyncio.TimeoutError:
                logger.warning(
                    "Timed out draining queue after %.2fs (remaining=%d)",
                    self._stop_timeout,
                    self._queue.qsize(),
                )

        for task in workers_snapshot:
            task.cancel()

        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(
                asyncio.gather(*workers_snapshot, return_exceptions=True),
                timeout=self._stop_timeout,
            )

        if cancel_running:
            for task in running_snapshot:
                if not task.done():
                    task.cancel()

        if running_snapshot:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*running_snapshot, return_exceptions=True),
                    timeout=self._stop_timeout,
                )

        async with self._lock:
            self._workers.clear()
            self._running.clear()
            self._pre_cancelled.clear()

    # ---------------------------
    # Public API
    # ---------------------------

    async def enqueue(
        self, job_id: str, indicator_id: str, request_dict: Dict[str, Any]
    ) -> None:
        """
        Enqueue a job for background execution.

        Raises:
            RuntimeError: if the runner is not active or stopping, queue is full, or duplicate job_id
                          is enqueued when duplicates are disallowed, or job_id was pre-cancelled.
        """
        job = _Job(job_id=job_id, indicator_id=indicator_id, request_dict=request_dict)

        async with self._lock:
            if not self._active or self._stopping.is_set():
                logger.error(
                    "Cannot enqueue job %s: runner is stopping/stopped",
                    job_id,
                    extra={"job_id": job_id},
                )
                raise RuntimeError("Job runner is not active")

            if job_id in self._pre_cancelled:
                logger.info(
                    "Rejecting enqueue for cancelled job %s",
                    job_id,
                    extra={"job_id": job_id},
                )
                raise RuntimeError("Job has been cancelled")

            if not self._allow_duplicates and job_id in self._running:
                logger.error(
                    "Duplicate enqueue for job %s", job_id, extra={"job_id": job_id}
                )
                raise RuntimeError("Duplicate job_id")

        try:
            self._queue.put_nowait(job)
            logger.debug(
                "Enqueued job %s for indicator %s",
                job_id,
                indicator_id,
                extra={"job_id": job_id, "indicator_id": indicator_id},
            )
        except asyncio.QueueFull:
            logger.error(
                "Job queue is full, rejecting job %s", job_id, extra={"job_id": job_id}
            )
            raise RuntimeError("Job queue is full")

    async def cancel_job(self, job_id: str) -> bool:
        """
        Cancel a job by ID (running or queued). If the job is not known yet,
        mark it as pre-emptively cancelled so a future enqueue is rejected.

        Returns:
            True if the job was running or queued and is now cancelled/marked; False is not returned to preserve
            original behavior, but could be returned if you'd like stricter signaling.
        """
        async with self._lock:
            task = self._running.get(job_id)
            if task is not None:
                if not task.done():
                    task.cancel()
                logger.info(
                    "Cancelled running job %s", job_id, extra={"job_id": job_id}
                )
                return True

            self._pre_cancelled.add(job_id)
            logger.info(
                "Marked job %s for cancellation before execution",
                job_id,
                extra={"job_id": job_id},
            )
            return True

    async def join(self) -> None:
        """Wait until all queued tasks have been processed (useful for tests or drain flows)."""
        await self._queue.join()

    # ---------------------------
    # Internals
    # ---------------------------

    async def _worker(self, worker_id: int) -> None:
        logger.info("Job worker %s started", worker_id, extra={"worker_id": worker_id})
        current_job: Optional[_Job] = None
        current_task: Optional[asyncio.Task] = None

        try:
            while True:
                job = await self._queue.get()
                current_job = job

                if job.job_id in self._pre_cancelled:
                    self._pre_cancelled.discard(job.job_id)
                    logger.info(
                        "Skipping cancelled job %s",
                        job.job_id,
                        extra={"job_id": job.job_id},
                    )
                    self._queue.task_done()
                    current_job = None
                    continue

                # Track running task
                job_task = asyncio.create_task(
                    self._execute_job(job.job_id, job.indicator_id, job.request_dict),
                    name=f"job:{job.job_id}:{job.indicator_id}",
                )
                current_task = job_task
                async with self._lock:
                    self._running[job.job_id] = job_task

                try:
                    await job_task
                except asyncio.CancelledError:
                    reason = (
                        "shutdown" if self._stopping.is_set() else "user cancellation"
                    )
                    logger.info(
                        "Job %s was cancelled (%s)",
                        job.job_id,
                        reason,
                        extra={"job_id": job.job_id, "reason": reason},
                    )
                finally:
                    async with self._lock:
                        self._running.pop(job.job_id, None)
                    self._queue.task_done()
                    current_task = None
                    current_job = None

        except asyncio.CancelledError:
            # Worker-level cancellation: ensure in-flight job is cancelled and awaited
            if current_task and not current_task.done():
                current_task.cancel()
                with suppress(asyncio.CancelledError):
                    await current_task
            logger.info(
                "Job worker %s cancelled", worker_id, extra={"worker_id": worker_id}
            )
            raise
        finally:
            logger.info(
                "Job worker %s stopped", worker_id, extra={"worker_id": worker_id}
            )

    async def _execute_job(
        self, job_id: str, indicator_id: str, request_dict: Dict[str, Any]
    ) -> None:
        """Execute a single job with validation and consistent failure reporting."""
        try:
            request = RunIndicatorRequest.model_validate(request_dict)
        except Exception:
            logger.exception(
                "Job %s invalid request payload", job_id, extra={"job_id": job_id}
            )
            return

        logger.info(
            "Processing job %s for indicator %s",
            job_id,
            indicator_id,
            extra={"job_id": job_id, "indicator_id": indicator_id},
        )

        try:
            await execute_indicator_worker(job_id, indicator_id)
            logger.info(
                "Job %s completed successfully", job_id, extra={"job_id": job_id}
            )
        except asyncio.CancelledError:
            logger.info(
                "Job %s execution was cancelled", job_id, extra={"job_id": job_id}
            )
            raise
        except Exception:
            # Capture full traceback
            logger.exception("Job %s failed", job_id, extra={"job_id": job_id})


# Singleton runner instance (keeps your module API stable)
job_runner = JobRunner()
