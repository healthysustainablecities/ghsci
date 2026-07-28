"""Process-local shared/exclusive coordinator gating mutations against factory reset.

The DB execution gate does NOT serialize filesystem writers (uploads, region-preview /
geocoding cache writes) and — crucially — the online factory reset deliberately runs its
minutes-long filesystem cleanup **outside** the DB gate (so the watchdog's DB probe stays
responsive). Without separate coordination, an uncoordinated ``POST/PUT/PATCH/DELETE``
could create a project or start a run mid-cleanup, letting reset finish with newly-created
state or a worker writing into directories being deleted.

This is a readers–writer coordinator, applied through one central FastAPI dependency
(``require_shared_maintenance_lease``) over every mutating request:

- ordinary mutations take a **shared** lease (they run concurrently — a large upload
  never blocks an unrelated preview);
- factory reset takes the **exclusive** lease;
- while the exclusive lease is pending or held, **new shared acquisitions fail fast** with
  ``MaintenanceInProgressError`` (503) — they never block;
- read-only requests take no lease.

Single-API-process only (in-process state); multi-worker API needs cross-process
coordination (out of scope, see the plan).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import anyio

from ghsci.api.errors import MaintenanceInProgressError

__all__ = ["MaintenanceCoordinator"]


class MaintenanceCoordinator:
    """Async shared/exclusive lease. ``_idle`` is set iff no shared lease is held."""

    def __init__(self) -> None:
        self._state = anyio.Lock()
        self._shared = 0
        self._exclusive = False  # exclusive lease pending-or-held
        self._idle = anyio.Event()
        self._idle.set()

    @asynccontextmanager
    async def shared(self) -> AsyncIterator[None]:
        """Acquire a shared lease for the duration of the block. Raises
        ``MaintenanceInProgressError`` immediately if an exclusive lease is
        pending/held (never blocks)."""
        async with self._state:
            if self._exclusive:
                raise MaintenanceInProgressError()
            if self._shared == 0:
                self._idle = anyio.Event()  # transitioning to non-idle
            self._shared += 1
        try:
            yield
        finally:
            async with self._state:
                self._shared -= 1
                if self._shared == 0:
                    self._idle.set()

    @asynccontextmanager
    async def exclusive(self) -> AsyncIterator[None]:
        """Acquire the exclusive lease: mark pending (new shared → 503), wait for
        in-flight shared leases to drain, then run the block. Pending state is cleared
        on exit/cancellation. Refuses if another exclusive is already active."""
        async with self._state:
            if self._exclusive:
                raise MaintenanceInProgressError()
            self._exclusive = True
            # No new shared lease can start now (they see ``_exclusive`` and 503), so
            # ``_idle`` won't be replaced; it will be set when the last in-flight
            # shared lease exits.
            idle = self._idle
        try:
            await idle.wait()
            yield
        finally:
            async with self._state:
                self._exclusive = False
