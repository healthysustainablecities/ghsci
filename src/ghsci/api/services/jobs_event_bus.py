import asyncio
from typing import AsyncGenerator, Set
from ghsci.api.models import JobEvent

class JobEventBus:
    _SENTINEL = object()

    def __init__(self):
        self._subscribers: Set[asyncio.Queue] = set()
        self._lock = asyncio.Lock()

    async def publish(self, event: JobEvent):
        async with self._lock:
            for queue in self._subscribers:
                await queue.put(event)

    async def shutdown(self):
        async with self._lock:
            for queue in self._subscribers:
                await queue.put(self._SENTINEL)

    async def subscribe(self) -> AsyncGenerator[JobEvent, None]:
        queue: asyncio.Queue = asyncio.Queue()
        async with self._lock:
            self._subscribers.add(queue)
        try:
            while True:
                event = await queue.get()
                if event is self._SENTINEL:
                    break
                yield event
        finally:
            async with self._lock:
                self._subscribers.remove(queue)

# Singleton instance
job_event_bus = JobEventBus()
