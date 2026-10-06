"""Shared file-I/O + HTTP-download primitives for loaders.

Single home for two patterns that were duplicated across the fetch loaders:

- :func:`atomic_write` — write to a unique temp sibling then atomically
  ``replace`` it into place, so a concurrent apply never sees a truncated file.
- :func:`download_to_file` — stream a URL to a local path with a connect/read
  split timeout and connection-establishment retries.

``download_to_file`` is the population + GTFS download policy (it was previously
``_population_fetch._download_to_cache``, which ``_gtfs_fetch`` reached into as a
private cross-module import). OsmLoader's Mode-B fetch keeps its OWN downloader:
it uses ``raise_for_status`` + no retry transport + interleaved MD5 verification
feeding the content-addressed artifact cache, so its retry/error semantics differ
deliberately — do not route it through here without changing its behaviour.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from ghsci.indicators._abort import raise_if_aborted
from ghsci.performance import current_task_performance

_DOWNLOAD_CHUNK = 1024 * 1024

# ponytail: process-local single-flight only — the racers we have are the
# source-prefetch thread vs the loader in ONE worker process. Cross-process
# duplicate downloads (two projects fetching the same country raster) are
# pre-existing and already safe via .part + atomic rename. Lock entries are
# never evicted; bounded by distinct sources per process (a handful).
# upgrade: a file lock beside the .part, only if duplicate cross-process
# fetches of the same source ever cost measurable bandwidth or wall time.
_INFLIGHT_GUARD = threading.Lock()
_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}


@contextmanager
def single_flight(key: str) -> Iterator[None]:
    """Serialize concurrent fetches of the same artifact within this process.

    The caller re-checks its cache inside the lock: the second flight arrives
    after the first landed and turns into a cache hit instead of a duplicate
    HTTP request."""
    with _INFLIGHT_GUARD:
        lock = _INFLIGHT_LOCKS.setdefault(key, threading.Lock())
    with lock:
        yield


def atomic_write(dest: Path, write_fn: Callable[[Path], object]) -> object:
    """Write to a unique temp sibling of ``dest`` then atomically ``replace`` it
    into place, so a concurrent apply never sees a truncated file. ``write_fn``
    receives the temp path and writes the payload; if it returns ``False`` the
    write is treated as "no content" and ``dest`` is left untouched (used by the
    404 / sparse-tile path). Returns whatever ``write_fn`` returned. The temp is
    always cleaned up. A uuid4 token names the temp (the prior ``id(obj)`` token
    recycled after GC)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + f".part-{uuid4().hex}")
    try:
        result = write_fn(part)
        if result is not False:
            part.replace(dest)
        return result
    finally:
        part.unlink(missing_ok=True)


def download_to_file(
    url: str,
    dest: Path,
    *,
    timeout_s: float,
    allow_missing: bool = False,
    transport: Any = None,
    headers: dict[str, str] | None = None,
    label: str = "source fetch",
) -> bool:
    """Stream ``url`` to ``dest`` via :func:`atomic_write` (``.part`` temp then
    atomic rename). Returns ``True`` on success. With ``allow_missing`` a 404
    returns ``False`` (used for the sparse GHSL tile grid, where ocean tiles
    legitimately 404); otherwise a non-200 raises ``RuntimeError`` with the URL.

    ``transport`` is an injection seam for tests (an ``httpx.MockTransport``);
    production passes ``None`` and gets an ``httpx.HTTPTransport(retries=3)``."""
    import httpx

    # Separate connect timeout: a dead/unreachable host should fail in
    # seconds, while reads stay generous (``timeout_s``) for the large
    # country/tile payloads (~90 MB for a WorldPop per-country file).
    timeout = httpx.Timeout(timeout_s, connect=30.0)
    # Retry only connection-establishment failures (transient DNS / TCP reset
    # on a long ~90 MB transfer). HTTPTransport(retries=) does NOT retry
    # mid-body read failures or 5xx — the ``.part`` temp + atomic rename
    # already guard against partial bodies, and silently re-pulling on a 5xx
    # could mask a real upstream outage. follow_redirects + timeout live on the
    # Client (WorldPop / GHSL 30x to the actual file).
    if transport is None:
        transport = httpx.HTTPTransport(retries=3)

    def _write(part: Path) -> bool:
        with (
            httpx.Client(
                transport=transport, follow_redirects=True, timeout=timeout
            ) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            if response.status_code == 404 and allow_missing:
                return False  # sparse-tile 404 → leave dest untouched
            if response.status_code != 200:
                raise RuntimeError(
                    f"{label} failed: HTTP {response.status_code} for {url}"
                )
            with part.open("wb") as fh:
                for chunk in response.iter_bytes(_DOWNLOAD_CHUNK):
                    # A cancelled run must not wait out the transfer: a slow
                    # upstream once held a Cancel for 12 minutes on a ~93 MB
                    # country file. The .part temp is discarded on the way out.
                    raise_if_aborted()
                    fh.write(chunk)
        return True

    # try/finally so a mid-transfer failure still attributes its seconds
    # (failed tasks keep partial timings); bytes only count landed payloads.
    recorder = current_task_performance()
    started = time.perf_counter()
    try:
        ok = atomic_write(dest, _write) is not False
    finally:
        if recorder is not None:
            recorder.add_phase("fetch_raw", time.perf_counter() - started)
    if ok and recorder is not None:
        try:
            recorder.increment("bytes_downloaded", dest.stat().st_size)
        except OSError:
            pass
    return ok
