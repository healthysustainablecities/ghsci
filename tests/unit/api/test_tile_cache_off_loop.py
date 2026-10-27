"""The map tile cache is called off the event loop, and a full cache no longer
stalls it.

cachelib's file cache prunes inside ``set``: once it holds ``threshold``
entries, every write lists the cache directory and opens every entry in it,
twice — about 20-30 ms per write at the 1024-entry default, measured on this
code's CI host. The tile route called it on the event loop, so once the cache
filled every new tile froze every request the process was serving.

The route over a stubbed project (``tests/_support/tile_burst.py``) measures
that: a burst of first reads against a cache at its cap, with a loop-lag
probe running. The bound is relative — the same burst against cachelib's
cache called on the loop, measured in the same test — so a busy CI box moves
both legs together. The absolute budgets (write p95 < 1 ms, lag p99 < 20 ms)
are ``bench/bench_tile_cache.py``'s.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from cachelib import FileSystemCache

from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.sqlite.tile_cache import open_map_tile_cache
from tests._support.tile_burst import (
    OnTheLoop,
    fill,
    percentile,
    stub_tile_app,
    tile_burst,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

_TILE = bytes(range(256)) * 64  # 16 KiB


def _deployment(tmp_path: Path) -> DeploymentConfig:
    return DeploymentConfig(cache={"dir": str(tmp_path / "cache")})


class _ThreadRecordingCache:
    def __init__(self) -> None:
        self.store: dict[str, Any] = {}
        self.threads: list[threading.Thread] = []

    def get(self, key: str) -> Any:
        self.threads.append(threading.current_thread())
        return self.store.get(key)

    def set(self, key: str, value: Any, timeout: int | None = None) -> bool:
        self.threads.append(threading.current_thread())
        self.store[key] = value
        return True


async def test_tile_cache_calls_run_off_the_event_loop() -> None:
    cache = _ThreadRecordingCache()
    app, url = stub_tile_app(cache, lambda z, x, y: _TILE)

    _, (miss, hit) = await tile_burst(app, url, [(14, 1, 1), (14, 1, 1)], concurrency=1)

    assert miss.status_code == hit.status_code == 200
    assert hit.headers["server-timing"] == 'cache;desc="hit"'
    # The miss looks, looks again under its stripe lock, then stores; the hit looks.
    assert len(cache.threads) == 4
    assert threading.current_thread() not in cache.threads


async def test_a_tile_burst_against_a_full_cache_keeps_the_loop_responsive(
    tmp_path: Path,
) -> None:
    deployment = _deployment(tmp_path)
    cap = deployment.cache.map_tiles.threshold
    burst = [(14, x, 7) for x in range(96)]  # every one a first read, so a write

    old = FileSystemCache(
        str(tmp_path / "cachelib"),
        threshold=cap,
        default_timeout=deployment.cache.map_tiles.ttl_s,
    )
    fill(old, cap, len(_TILE))
    app, url = stub_tile_app(
        OnTheLoop(old, threading.current_thread()), lambda z, x, y: _TILE
    )
    old_lags, responses = await tile_burst(app, url, burst, concurrency=8)
    assert {r.status_code for r in responses} == {200}

    new = open_map_tile_cache(deployment)
    fill(new, cap, len(_TILE))
    app, url = stub_tile_app(new, lambda z, x, y: _TILE)
    new_lags, responses = await tile_burst(app, url, burst, concurrency=8)
    assert {r.status_code for r in responses} == {200}
    close = getattr(new, "close", None)
    if close is not None:
        close()

    old_p99, new_p99 = percentile(old_lags, 99), percentile(new_lags, 99)
    assert new_p99 < old_p99 / 3, (
        f"loop lag p99 {new_p99 * 1e3:.1f} ms against cachelib on the loop's "
        f"{old_p99 * 1e3:.1f} ms"
    )


def _timing_kind(timing: str) -> str:
    """A read's duration differs run to run; where the time went does not."""
    return "db;dur=…" if timing.startswith("db;dur=") else timing


@pytest.mark.parametrize("tile", [_TILE, None], ids=["tile", "empty"])
async def test_a_cached_tile_is_served_as_before(
    tmp_path: Path, tile: bytes | None
) -> None:
    """The same bytes and the same headers, first read and cached, whichever
    cache holds them. An empty tile is cached too, and stays a 204."""

    def _served(cache: Any) -> Any:
        return stub_tile_app(cache, lambda z, x, y: tile)

    served = {}
    for name, cache in (
        ("cachelib", FileSystemCache(str(tmp_path / "cachelib"), threshold=16)),
        ("store", open_map_tile_cache(_deployment(tmp_path))),
    ):
        app, url = _served(cache)
        _, responses = await tile_burst(app, url, [(14, 3, 3)] * 2, concurrency=1)
        served[name] = [
            (
                r.status_code,
                r.content,
                r.headers.get("content-type"),
                r.headers.get("cache-control"),
                r.headers.get("etag"),
                _timing_kind(r.headers["server-timing"]),
            )
            for r in responses
        ]
        close = getattr(cache, "close", None)
        if close is not None:
            close()

    assert served["store"] == served["cachelib"]
    (first, cached) = served["store"]
    assert first[0] == cached[0] == (200 if tile else 204)
    assert first[5] == "db;dur=…" and cached[5] == 'cache;desc="hit"'
    assert cached[3] == "private, max-age=31536000, immutable"
