"""Reading through the app's map tile cache (``app.state.map_tile_cache``).

Every cache call blocks on a file, so none runs on the event loop: a write that
evicts would hold every request this process is serving. Concurrent misses for one
key coalesce on a striped lock, so the value is produced once and the requests that
waited find it cached.
"""

from __future__ import annotations

import zlib
from collections.abc import Awaitable, Callable

import anyio
from fastapi import Request


async def cached(request: Request, key: str) -> bytes | None:
    """The bytes cached under ``key``; ``None`` on a miss."""
    state = request.app.state
    value = await anyio.to_thread.run_sync(
        state.map_tile_cache.get, key, limiter=state.map_tile_cache_limiter
    )
    return value if isinstance(value, bytes) else None


async def cached_or_produced(
    request: Request, key: str, produce: Callable[[], Awaitable[bytes]]
) -> tuple[bytes, bool]:
    """The bytes under ``key``, produced and cached on a miss, and whether they were
    a hit. An exception from ``produce`` caches nothing."""
    state = request.app.state
    locks = state.map_tile_locks
    async with locks[zlib.crc32(key.encode()) % len(locks)]:
        # Another request for this key may have filled it while this one waited.
        hit = await cached(request, key)
        if hit is not None:
            return hit, True
        value = await produce()
        # The set completes before the stripe is released, so a request waiting on
        # it finds the value rather than producing it again.
        await anyio.to_thread.run_sync(
            state.map_tile_cache.set, key, value, limiter=state.map_tile_cache_limiter
        )
        return value, False
