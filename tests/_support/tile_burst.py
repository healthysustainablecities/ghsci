"""The real tile route over a project that exists only in memory, for
measuring what the server's tile cache costs the event loop.

Everything the route reads is stubbed except the cache: the control plane
names one built generation, the project's tile read returns fixed bytes at
once, so a burst of versioned tile requests spends its time in the route's
own work and in the cache under test. Shared by
``tests/unit/api/test_tile_cache_off_loop.py`` and ``bench/bench_tile_cache.py``.

``probe_loop_lag`` is the loop-lag probe: a task that asks to sleep a
millisecond and records how late it wakes. Anything that holds the event loop
— a cache prune run on it, say — shows up as lateness.
"""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Callable, Sequence
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import anyio.from_thread
import httpx
from fastapi import FastAPI

from ghsci.api import create_app
from ghsci.api.layers_service import manifest_schema_version
from ghsci.api.map_generation import MapGeneration

_CONFIG_HASH = "c" * 64


def stub_tile_app(
    cache: Any, read_tile: Callable[[int, int, int], bytes | None]
) -> tuple[FastAPI, str]:
    """An app whose ``network`` tiles come from ``read_tile(z, x, y)`` and are
    cached in ``cache``; returns it and a URL template for the live generation."""
    project_id, run_id, snapshot_id = uuid4(), uuid4(), uuid4()
    generation = MapGeneration(
        config_hash=_CONFIG_HASH,
        apply_run_id=run_id,
        schema_version=manifest_schema_version(),
    )
    project = SimpleNamespace(
        feature=SimpleNamespace(
            read_layer_tile=lambda **kw: read_tile(kw["z"], kw["x"], kw["y"])
        )
    )
    backend = SimpleNamespace(
        project_config=SimpleNamespace(
            get_project=lambda pid: None,
            get_snapshot=lambda sid: SimpleNamespace(config_hash=_CONFIG_HASH),
        ),
        open_project_backend=lambda pid: project,
    )
    plane = SimpleNamespace(
        workflow=SimpleNamespace(
            find_active_workflow=lambda project_id, scenario_key: None,
            get_phase=lambda phase_id: SimpleNamespace(workflow_run_id="workflow"),
            get_workflow=lambda workflow_id: SimpleNamespace(
                config_snapshot_id=str(snapshot_id)
            ),
        ),
        phase_output=SimpleNamespace(
            get_current=lambda project_id, scenario_key, phase_key: SimpleNamespace(
                current_output_id="output"
            ),
            get_output=lambda output_id: SimpleNamespace(phase_run_id=str(run_id)),
        ),
    )
    app = create_app(backend, reconcile_at_startup=False)
    app.state.control_plane = plane
    app.state.map_tile_cache = cache
    url = (
        f"/api/v1/projects/{project_id}/tiles/network/{{z}}/{{x}}/{{y}}.mvt"
        f"?v={generation.version}"
    )
    return app, url


class OnTheLoop:
    """A cache whose every call runs on the event loop's thread — where the
    tile route made them before it moved cache calls to worker threads. A call
    that arrives on a worker thread is handed back to the loop and waited for,
    so the loop is held for exactly as long as the cache takes."""

    def __init__(self, cache: Any, loop_thread: threading.Thread) -> None:
        self._cache = cache
        self._loop_thread = loop_thread

    def _on_loop(self, call: Callable[..., Any], *args: Any) -> Any:
        if threading.current_thread() is self._loop_thread:
            return call(*args)
        return anyio.from_thread.run_sync(call, *args)

    def get(self, key: str) -> Any:
        return self._on_loop(self._cache.get, key)

    def set(self, key: str, value: Any, timeout: int | None = None) -> Any:
        return self._on_loop(self._cache.set, key, value, timeout)


def fill(cache: Any, entries: int, size: int) -> None:
    """Bring ``cache`` to ``entries`` tiles of ``size`` bytes: at its cap, each
    later write has to evict."""
    payload = bytes(range(256)) * (size // 256) + bytes(size % 256)
    for i in range(entries):
        cache.set(f"fill-{i}", payload)


async def probe_loop_lag(stop: asyncio.Event, interval_s: float = 0.001) -> list[float]:
    """How late, in seconds, each of a series of ``interval_s`` sleeps woke."""
    loop = asyncio.get_running_loop()
    lags: list[float] = []
    while not stop.is_set():
        due = loop.time() + interval_s
        await asyncio.sleep(interval_s)
        lags.append(max(0.0, loop.time() - due))
    return lags


async def tile_burst(
    app: FastAPI,
    url: str,
    tiles: Sequence[tuple[int, int, int]],
    *,
    concurrency: int,
) -> tuple[list[float], list[httpx.Response]]:
    """Request every tile, ``concurrency`` at a time (a browser's connections),
    with the loop-lag probe running throughout; the lags and the responses.

    One unversioned tile first, unmeasured and uncached: an app's first request
    builds its middleware stack and starts worker threads, ~100 ms on the loop
    that would otherwise be charged to whichever cache is under test."""
    gate = asyncio.Semaphore(concurrency)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await client.get(url.split("?")[0].format(z=0, x=0, y=0))

        async def _one(z: int, x: int, y: int) -> httpx.Response:
            async with gate:
                return await client.get(url.format(z=z, x=x, y=y))

        stop = asyncio.Event()
        probe = asyncio.create_task(probe_loop_lag(stop))
        try:
            responses = await asyncio.gather(*(_one(*tile) for tile in tiles))
        finally:
            stop.set()
        lags = await probe
    return lags, list(responses)


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile, ``q`` in [0, 100]."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]
