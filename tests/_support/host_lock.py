"""One test run at a time on the host, across xdist workers and CI jobs.

The CI runners are four checkouts on one machine that also serves production,
and each job runs its tiers under xdist, so the same test can run in several
workers of one job and in several jobs at once. For a test that runs a whole
city through data preparation and indicators, that is several copies of about
2 GB resident each, on a box that also runs production: such a run's worker was
killed mid-test, which xdist reports with no traceback.

``host_lock`` is held by one process on the host at a time. The others wait at
it, while every other test goes on. It is an ``flock`` (filelock's Unix lock,
without its fallback to a lock that is a file's existence), so the kernel drops
it when its holder dies: a worker killed while holding it leaves nothing held.
It lives in /tmp, not the job's temp directory, because /tmp is the one
directory every runner shares.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from filelock import FileLock, Timeout

REFERENCE_PROJECT_LOCK = Path("/tmp/ghsci-tests-reference-project.lock")
"""Taken by every test that runs the Las Palmas reference project
(``las_palmas_2025_reference_template``) through its data preparation and
indicators."""


@contextmanager
def host_lock(path: Path, *, timeout_s: float) -> Iterator[float]:
    """Hold the lock at ``path``; yields the seconds spent waiting for it.

    A test still waiting after ``timeout_s`` fails by name, rather than running
    on into the job's timeout, which reports only "cancelled".
    """
    lock = FileLock(path, poll_interval=0.5, fallback_to_soft=False)
    started = time.monotonic()
    try:
        lock.acquire(timeout=timeout_s)
    except Timeout:
        pytest.fail(
            f"waited {timeout_s:g} s for {path}: another test run on this host "
            "held it all that time",
            pytrace=False,
        )
    try:
        yield time.monotonic() - started
    finally:
        lock.release()
