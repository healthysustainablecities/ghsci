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

The same rejection serves a second purpose: the **deploy admission barrier**. A
deploy that swapped the release out from under a running apply would leave a
half-written project database, so the switch waits for real quiescence — and the
only way to know a lease will not start *between* the check and the switch is for
the API itself to refuse it. ``admission_blocked`` is therefore evaluated inside
``_state``, before ``_shared`` is incremented. Existing leases stay counted, so
the drain still terminates; reads keep serving throughout, because reads take no
lease.

Single-API-process only (in-process state); multi-worker API needs cross-process
coordination (out of scope, see the plan). That is also why a CLI cannot
substitute for ``GET /api/v1/system/admission``: one process cannot read
another's in-memory lease count.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import anyio

from ghsci.api.errors import MaintenanceInProgressError

__all__ = ["MaintenanceCoordinator"]


class MaintenanceCoordinator:
    """Async shared/exclusive lease. ``_idle`` is set iff no shared lease is held."""

    def __init__(
        self, *, admission_blocked: Callable[[], bool] = lambda: False
    ) -> None:
        self._state = anyio.Lock()
        self._shared = 0
        self._exclusive = False  # exclusive lease pending-or-held
        self._idle = anyio.Event()
        self._idle.set()
        self._admission_blocked = admission_blocked

    @property
    def shared_lease_count(self) -> int:
        """In-flight shared leases. Read without the lock deliberately: this is
        an observation for the deploy drain loop, which polls until it reads
        zero, not a value anything decides on."""
        return self._shared

    @property
    def idle(self) -> bool:
        return self._shared == 0

    @property
    def admission_blocked(self) -> bool:
        return self._admission_blocked()

    @asynccontextmanager
    async def shared(self, *, ignore_admission: bool = False) -> AsyncIterator[None]:
        """Acquire a shared lease for the duration of the block. Raises
        ``MaintenanceInProgressError`` immediately if an exclusive lease is
        pending/held, or if deploy admission is blocked (never blocks).

        ``ignore_admission`` is for the requests that REDUCE work — cancelling a
        run — and it is a deadlock fix, not a convenience. The admission marker
        exists so a deploy can drain in-flight work before swapping the release;
        the drain then waits for exactly the run that cancel would end, while the
        marker refuses the cancel. Nothing resolves that but the drain timing out
        after 15 minutes. A cancel takes a shared lease like any other mutating
        request and is still refused by a factory reset's exclusive lease, which
        is a different thing: that one is deleting the data underneath it.
        """
        async with self._state:
            # Both checks happen INSIDE ``_state`` and BEFORE the increment, so
            # there is no check-to-increment window a lease could slip through.
            if self._exclusive:
                raise MaintenanceInProgressError(reason="reset")
            if self._admission_blocked() and not ignore_admission:
                raise MaintenanceInProgressError(reason="deploy")
            # Unchanged, and load-bearing: ``exclusive()`` captures ``self._idle``
            # and awaits that exact object. Replacing the event while
            # ``_shared > 0`` would leave the waiter holding one nobody sets —
            # a deadlock, not a refactor.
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
