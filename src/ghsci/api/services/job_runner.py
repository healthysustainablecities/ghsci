"""In-process async job runner using a single asyncio.Queue.

This module defines a minimal runner that can be started on application startup
and stopped on shutdown. Handlers can enqueue jobs for execution by the
background consumer which calls the indicator worker.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, Set, Tuple

from ghsci.api.models import RunIndicatorRequest
from ghsci.api.services.job_executor import execute_indicator_worker
from ghsci.settings import settings

logger = logging.getLogger(__name__)


class JobRunner:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[Tuple[str, str, Dict[str, Any]]] = asyncio.Queue(
            maxsize=settings.core.job_queue_maxsize
        )
        self._consumer_task: Optional[asyncio.Task] = None
        self._stopped: asyncio.Event = asyncio.Event()
        self._lock: asyncio.Lock = asyncio.Lock()
        self._running_jobs: Dict[str, asyncio.Task] = {}
        self._cancelled_jobs: Set[str] = set()

    async def _consume(self) -> None:
        logger.info("Job consumer started")
        try:
            while not self._stopped.is_set():
                try:
                    job_id, indicator_id, request_dict = await asyncio.wait_for(
                        self._queue.get(), timeout=settings.core.job_queue_timeout
                    )
                except asyncio.TimeoutError:
                    continue

                # Check if job was cancelled before starting
                if job_id in self._cancelled_jobs:
                    logger.info(f"Skipping cancelled job {job_id}")
                    self._cancelled_jobs.discard(job_id)
                    self._queue.task_done()
                    continue

                # Create and track job task
                job_task = asyncio.create_task(
                    self._execute_job(job_id, indicator_id, request_dict)
                )
                async with self._lock:
                    self._running_jobs[job_id] = job_task

                try:
                    await job_task
                except asyncio.CancelledError:
                    logger.info(f"Job {job_id} was cancelled")
                finally:
                    async with self._lock:
                        self._running_jobs.pop(job_id, None)
                    self._queue.task_done()

        except asyncio.CancelledError:
            logger.info("Job consumer cancelled")
            raise
        finally:
            logger.info("Job consumer stopped")

    async def _execute_job(
        self, job_id: str, indicator_id: str, request_dict: Dict[str, Any]
    ) -> None:
        """Execute a single job with cancellation support."""
        try:
            request = RunIndicatorRequest.model_validate(request_dict)
            logger.info(f"Processing job {job_id} for indicator {indicator_id}")
            await execute_indicator_worker(job_id, indicator_id, request)
            logger.info(f"Job {job_id} completed successfully")
        except asyncio.CancelledError:
            logger.info(f"Job {job_id} execution was cancelled")
            raise
        except Exception as e:
            logger.error(f"Job {job_id} failed: {e}", exc_info=True)

    async def start(self) -> None:
        async with self._lock:
            if self._consumer_task is None or self._consumer_task.done():
                self._stopped.clear()
                self._consumer_task = asyncio.create_task(self._consume())
                logger.info("Job runner started")

    async def stop(self) -> None:
        async with self._lock:
            if self._consumer_task is None:
                return

            logger.info("Stopping job runner...")
            self._stopped.set()

            try:
                await asyncio.wait_for(
                    self._consumer_task, timeout=settings.core.job_runner_timeout
                )
            except asyncio.TimeoutError:
                logger.warning("Job runner did not stop gracefully, cancelling...")
                self._consumer_task.cancel()
                try:
                    await self._consumer_task
                except asyncio.CancelledError:
                    pass

            self._consumer_task = None
            logger.info("Job runner stopped")

    def enqueue(
        self, job_id: str, indicator_id: str, request_dict: Dict[str, Any]
    ) -> None:
        """Enqueue a job to be executed by the background consumer."""

        if self._consumer_task is None or self._consumer_task.done():
            logger.error(f"Cannot enqueue job {job_id}: consumer is not running")
            raise RuntimeError("Job runner is not active")

        try:
            self._queue.put_nowait((job_id, indicator_id, request_dict))
            logger.debug(f"Enqueued job {job_id} for indicator {indicator_id}")
        except asyncio.QueueFull:
            logger.error(f"Job queue is full, rejecting job {job_id}")
            raise RuntimeError("Job queue is full")

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a running job by ID."""
        async with self._lock:
            if job_id in self._running_jobs:
                job_task = self._running_jobs[job_id]
                job_task.cancel()
                logger.info(f"Cancelled running job {job_id}")
                return True

            # If job is queued but not yet started, mark for cancellation
            self._cancelled_jobs.add(job_id)
            logger.info(f"Marked queued job {job_id} for cancellation")
            return True


# Singleton runner instance
job_runner = JobRunner()
