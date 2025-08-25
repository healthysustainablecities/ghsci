"""In-process async job runner using a single asyncio.Queue.

This module defines a minimal runner that can be started on application startup
and stopped on shutdown. Handlers can enqueue jobs for execution by the
background consumer which calls the indicator worker.
"""

from __future__ import annotations

import asyncio
from typing import Optional, Dict, Any, Tuple

from ghsci.api.models import RunIndicatorRequest
from ghsci.api.services.job_executor import execute_indicator_worker


class JobRunner:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[Tuple[str, str, Dict[str, Any]]] = asyncio.Queue()
        self._consumer_task: Optional[asyncio.Task] = None
        self._stopped: asyncio.Event = asyncio.Event()

    async def _consume(self) -> None:
        try:
            while not self._stopped.is_set():
                try:
                    job_id, indicator_id, request_dict = await asyncio.wait_for(self._queue.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
                try:
                    request = RunIndicatorRequest.model_validate(request_dict)
                    await execute_indicator_worker(job_id, indicator_id, request)
                finally:
                    self._queue.task_done()
        except asyncio.CancelledError:
            pass

    def start(self) -> None:
        if self._consumer_task is None or self._consumer_task.done():
            self._stopped.clear()
            self._consumer_task = asyncio.create_task(self._consume())

    async def stop(self) -> None:
        self._stopped.set()
        if self._consumer_task is not None:
            self._consumer_task.cancel()
            try:
                await self._consumer_task
            except asyncio.CancelledError:
                pass
            self._consumer_task = None

    def enqueue(self, job_id: str, indicator_id: str, request_dict: Dict[str, Any]) -> None:
        """Enqueue a job to be executed by the background consumer."""
        self._queue.put_nowait((job_id, indicator_id, request_dict))


# Singleton runner instance
job_runner = JobRunner()


