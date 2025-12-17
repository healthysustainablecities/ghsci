import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import AsyncGenerator, DefaultDict, Dict, Set

logger = logging.getLogger(__name__)


class JobStream:
    """In-memory job update broadcaster backed by asyncio queues."""

    def __init__(self, max_queue_size: int = 100) -> None:
        self._subscribers: DefaultDict[str, Set[asyncio.Queue]] = defaultdict(set)
        self._lock = asyncio.Lock()
        self._max_queue_size = max_queue_size

    async def publish(self, update: Dict) -> None:
        """Publish a job update to all relevant subscribers."""
        job_id = update.get("job_id")
        timestamp = update.get("timestamp")
        if timestamp is None:
            update = {**update, "timestamp": datetime.now(timezone.utc).isoformat()}

        targets: Set[asyncio.Queue] = set()
        async with self._lock:
            for key in ("all", job_id):
                if key and key in self._subscribers:
                    targets.update(self._subscribers[key])

        for queue in targets:
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(update)
            except asyncio.QueueFull:
                logger.warning("Dropping update for job %s (slow consumer)", job_id)

    async def subscribe(self, job_id: str) -> AsyncGenerator[Dict, None]:
        """Yield updates for the given job_id (or all jobs)."""
        key = job_id or "all"
        queue: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)

        async with self._lock:
            self._subscribers[key].add(queue)

        try:
            while True:
                update = await queue.get()
                yield update
        finally:
            async with self._lock:
                subscribers = self._subscribers.get(key)
                if subscribers:
                    subscribers.discard(queue)
                    if not subscribers:
                        self._subscribers.pop(key, None)


job_stream = JobStream()
