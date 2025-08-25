import asyncio
import logging
from typing import AsyncGenerator, Set
from ghsci.api.models import JobEvent
from ghsci.settings import settings

logger = logging.getLogger(__name__)

class JobEventBus:
    _SENTINEL = object()

    def __init__(self):
        self._subscribers: Set[asyncio.Queue] = set()
        self._lock = asyncio.Lock()
        self._shutdown_event = asyncio.Event()

    async def publish(self, event: JobEvent):
        if self._shutdown_event.is_set():
            logger.warning("Attempted to publish event after shutdown")
            return
            
        async with self._lock:
            failed_queues = set()
            for queue in self._subscribers:
                try:
                    # Add timeout to prevent blocking on full queues
                    await asyncio.wait_for(queue.put(event), timeout=settings.core.event_bus_timeout)
                except (asyncio.TimeoutError, Exception) as e:
                    logger.warning(f"Failed to deliver event to subscriber: {e}")
                    failed_queues.add(queue)
            
            # Clean up failed queues
            self._subscribers -= failed_queues

    async def shutdown(self):
        self._shutdown_event.set()
        async with self._lock:
            for queue in self._subscribers:
                try:
                    await queue.put(self._SENTINEL)
                except Exception as e:
                    logger.error(f"Error during shutdown notification: {e}")

    async def subscribe(self) -> AsyncGenerator[JobEvent, None]:
        # Limit queue size to prevent memory issues
        queue: asyncio.Queue = asyncio.Queue(maxsize=100)
        async with self._lock:
            self._subscribers.add(queue)
        try:
            while not self._shutdown_event.is_set():
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=settings.core.event_bus_timeout)
                    if event is self._SENTINEL:
                        break
                    yield event
                except asyncio.TimeoutError:
                    continue  # Check shutdown event
        finally:
            async with self._lock:
                self._subscribers.discard(queue)  # Use discard to avoid KeyError

# Singleton instance
job_event_bus = JobEventBus()
