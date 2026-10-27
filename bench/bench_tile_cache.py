# ruff: noqa: T201
"""What the server's map tile cache costs at its cap: cachelib's file cache
against the SQLite tile store that replaced it.

Two questions, both on a cache already holding its 1024-entry cap, so every
write has to evict:

  write — how long one write takes, at three tile sizes spanning the measured
          means (16 KiB, 64 KiB, and 220 KiB, Rome's mean), plus 220 KiB tiles
          under a byte budget that binds before the entry cap.
  lag   — how late the event loop wakes during a burst of first reads through
          the real tile route (``tests/_support/tile_burst.py``), with cachelib
          called on the loop as the route did, and the store off it.

The store is held to the tile cache budget of
``docs/architecture/26_FRONTEND_PERFORMANCE.md``: write p95 under 1 ms at every
size, and loop lag p99 under 20 ms during the burst. The exit status is
non-zero when it misses one. The unit tests hold the same comparison
relatively (``tests/unit/api/test_tile_cache_off_loop.py``); these absolute
bounds depend on the machine, which is why they live here.

Usage (venv python; the directory decides the disk, default the temp dir):
  python bench/bench_tile_cache.py [directory]

Results append to bench/results/tile_cache.jsonl (one JSON object per run).
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
RESULTS = BENCH_DIR / "results" / "tile_cache.jsonl"
sys.path.insert(0, str(BENCH_DIR.parent / "src"))
sys.path.insert(0, str(BENCH_DIR.parent))

from cachelib import FileSystemCache  # noqa: E402

from ghsci.settings.deployment import MapTileCachePolicy  # noqa: E402
from ghsci.storage.sqlite.tile_cache import SqliteTileStore  # noqa: E402
from tests._support.tile_burst import (  # noqa: E402
    OnTheLoop,
    fill,
    percentile,
    stub_tile_app,
    tile_burst,
)

#: The tile cache budget (26_FRONTEND_PERFORMANCE.md).
WRITE_P95_BUDGET_MS = 1.0
LAG_P99_BUDGET_MS = 20.0
POLICY = MapTileCachePolicy()
CAP = POLICY.threshold
KIB = 1024


def _cachelib(directory: Path) -> FileSystemCache:
    return FileSystemCache(str(directory), threshold=CAP, default_timeout=POLICY.ttl_s)


def _store(directory: Path, max_bytes: int = POLICY.max_bytes) -> SqliteTileStore:
    return SqliteTileStore(
        directory / "tiles.sqlite",
        max_entries=CAP,
        max_bytes=max_bytes,
        ttl_s=POLICY.ttl_s,
    )


def _timed_ms(call: Callable[[], Any], n: int, pace_s: float = 0.0) -> list[float]:
    times = []
    for _ in range(n):
        t0 = time.perf_counter()
        call()
        times.append((time.perf_counter() - t0) * 1000)
        time.sleep(pace_s)
    return times


def _summary(times: list[float]) -> dict[str, float]:
    return {f"p{q}_ms": round(percentile(times, q), 3) for q in (50, 95, 99)}


def _writes(cache: Any, size: int, n: int) -> list[float]:
    """``n`` writes at the cap, paced at the rate first reads can arrive.

    A tile is written after its first read, which the DB gate runs eight at a
    time at 50-300 ms each (26_FRONTEND_PERFORMANCE.md), so ~50 writes a second
    is a busy server. Unpaced, 220 KiB writes back to back are a 200 MB/s
    stream, and the kernel's dirty-page throttling, not the cache, sets the
    tail. The fill is flushed first for the same reason.
    """
    fill(cache, CAP, size)
    os.sync()
    payload = bytes(size)
    counter = iter(range(1_000_000))
    return _timed_ms(lambda: cache.set(f"new-{next(counter)}", payload), n, 0.02)


def write_leg(root: Path) -> list[dict[str, Any]]:
    rows = []
    for label, size, max_bytes in (
        ("16 KiB", 16 * KIB, POLICY.max_bytes),
        ("64 KiB", 64 * KIB, POLICY.max_bytes),
        ("220 KiB", 220 * KIB, POLICY.max_bytes),
        ("220 KiB, 64 MiB budget", 220 * KIB, 64 * KIB * KIB),
    ):
        with tempfile.TemporaryDirectory(dir=root) as scratch:
            base = Path(scratch)
            old = _writes(_cachelib(base / "cachelib"), size, 100)
            store = _store(base / "store", max_bytes)
            new = _writes(store, size, 500)
            reads = _timed_ms(partial(store.get, "new-499"), 1000)
            store.close()
        row = {
            "leg": "write",
            "tiles": label,
            "cachelib": _summary(old),
            "store": _summary(new),
            "store_read": _summary(reads),
            "ok": percentile(new, 95) < WRITE_P95_BUDGET_MS,
        }
        rows.append(row)
        print(json.dumps(row))
    return rows


async def _burst(cache: Any) -> list[float]:
    tile = bytes(64 * KIB)
    app, url = stub_tile_app(cache, lambda z, x, y: tile)
    lags, responses = await tile_burst(
        app, url, [(15, x, 9) for x in range(256)], concurrency=8
    )
    assert {r.status_code for r in responses} == {200}
    return [lag * 1000 for lag in lags]


def lag_leg(root: Path) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        base = Path(scratch)
        old_cache = _cachelib(base / "cachelib")
        fill(old_cache, CAP, 64 * KIB)

        async def _old() -> list[float]:
            return await _burst(OnTheLoop(old_cache, threading.current_thread()))

        old = asyncio.run(_old())
        store = _store(base / "store")
        fill(store, CAP, 64 * KIB)
        new = asyncio.run(_burst(store))
        store.close()
    row = {
        "leg": "lag",
        "tiles": "256 first reads of 64 KiB, 8 at a time",
        "cachelib_on_loop": {**_summary(old), "max_ms": round(max(old), 3)},
        "store_off_loop": {**_summary(new), "max_ms": round(max(new), 3)},
        "ok": percentile(new, 99) < LAG_P99_BUDGET_MS,
    }
    print(json.dumps(row))
    return row


def main() -> None:
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.gettempdir())
    rows = [*write_leg(root), lag_leg(root)]
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a") as fh:
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        for row in rows:
            fh.write(json.dumps({"at": stamp, "dir": str(root), **row}) + "\n")
    sys.exit(0 if all(row["ok"] for row in rows) else 1)


if __name__ == "__main__":
    main()
