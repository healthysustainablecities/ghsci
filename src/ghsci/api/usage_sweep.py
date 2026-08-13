"""The per-account storage sweep: a background operation, not a request.

Measuring is ``rglob`` plus a ``stat`` per file, across every account — seconds
to minutes on a real deployment. A synchronous handler would be the wrong shape
in four ways at once: nginx's ``proxy_read_timeout`` is an hour, so the request
would simply hang; the API client sets no timeout or abort signal, so the tab
would spin with no cancel; any deploy or ``Restart=on-failure`` would kill it
with zero rows written and zero log lines; and it would block the event loop.

So the POST returns 202 and this runs in the lifespan task group, on a thread,
holding the shared maintenance lease **per account** rather than for the run.

Nothing here is a quota: it measures, it never refuses.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ghsci.api.admin_usage import (
    StorageOverlapError,
    assert_roots_disjoint,
    measure_one,
)
from ghsci.api.errors import MaintenanceInProgressError
from ghsci.auth.sessions import utcnow

logger = logging.getLogger("ghsci.usage")

#: How many times one account's measurement is retried when a transient
#: exclusive holder — a routine account deletion, a cache purge — refuses the
#: lease. Bounded: the alternative is a sweep that never finishes on a busy box.
_LEASE_ATTEMPTS = 5
_LEASE_BACKOFF_S = 0.5


@dataclass
class SweepStatus:
    """In memory, deliberately: ``replace_all`` is a single atomic write at the
    end, so a process that dies mid-sweep loses the status and keeps the last
    good cache. That is exactly the right outcome, and it is why this needs no
    durable ledger of its own.

    A restart therefore also erases ``error`` — which is why every abort path
    logs as well. The logs are what an on-call engineer has.
    """

    running: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    accounts_done: int = 0
    accounts_total: int = 0
    error: str | None = None
    #: Captured from the request that asked for the sweep, so the audit line the
    #: background task emits can be tied to the administrator who clicked.
    actor_id: str | None = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "accounts_done": self.accounts_done,
            "accounts_total": self.accounts_total,
            "error": self.error,
        }


@dataclass
class SweepState:
    """Published on ``app.state`` by the lifespan. The request handler sets the
    event; the lifespan child does the work."""

    status: SweepStatus = field(default_factory=SweepStatus)
    requested: asyncio.Event = field(default_factory=asyncio.Event)


def _owner_projects(backend: Any) -> dict[str, list[str]]:
    """Project ids grouped by owner, from the AUTHORITATIVE DuckDB tier."""

    grouped: dict[str, list[str]] = defaultdict(list)
    for record in backend.project_config.list_projects():
        owner = getattr(record, "owner_id", None)
        if owner is not None:
            grouped[str(owner)].append(str(record.id))
    return dict(grouped)


def _account_ids(runtime: Any) -> list[str]:
    with runtime.store.repository() as repo:
        return [str(user.id) for user in repo.list_users()]


async def run_sweep(app: Any, stop: asyncio.Event) -> None:
    """Measure every account, then swap the cache in one write.

    The lease is taken and released **per account**. Holding it for the whole
    run is wrong three ways: a routine ``DELETE /admin/users/{id}`` takes the
    EXCLUSIVE lease and waits for drain with no timeout, so it would hang for
    the sweep's full duration while every mutation on the box 503s; a deploy
    polls the shared-lease count to zero and *aborts* on a 900-second timeout
    rather than waiting; and the deletion reconciler already demonstrates the
    per-pass shape.

    A rejected lease is RETRIED, not fatal: ``shared()`` raises the same error
    for a transient exclusive holder as for a deploy, so aborting on it would
    let any routine deletion destroy every sweep it overlapped — the very
    operation the per-account lease exists to unblock.
    """

    state: SweepState = app.state.usage_sweep
    status = state.status
    deployment = getattr(app.state, "deployment", None)
    plane = getattr(app.state, "control_plane", None)
    backend = getattr(app.state, "backend", None)
    runtime = getattr(app.state, "auth_runtime", None)
    coordinator = getattr(app.state, "maintenance", None)

    if deployment is None or plane is None or backend is None or runtime is None:
        status.error = "storage measurement is unavailable on this deployment"
        return

    started = utcnow()
    status.error = None
    status.finished_at = None
    status.accounts_done = 0

    try:
        # Static configuration, so checked once rather than per account.
        assert_roots_disjoint(deployment)
    except StorageOverlapError as exc:
        # Refuse rather than store a double-counted number: the columns are NOT
        # NULL, and writing nothing would be indistinguishable from never
        # measured.
        status.error = str(exc)
        logger.error("user storage sweep refused: %s", exc)
        return

    owners = await asyncio.to_thread(_owner_projects, backend)
    account_ids = await asyncio.to_thread(_account_ids, runtime)
    status.accounts_total = len(account_ids)

    rows = []
    for owner_id in account_ids:
        if stop.is_set():
            # Shutdown. Abandon without writing — a partial table would stamp
            # fresh timestamps on accounts that were never measured.
            status.error = "interrupted by shutdown"
            logger.info("user storage sweep aborted reason=shutdown")
            return
        if coordinator is not None and coordinator.admission_blocked:
            status.error = "aborted: maintenance or deploy in progress"
            logger.warning("user storage sweep aborted reason=admission_blocked")
            return

        row = await _measure_with_lease(
            coordinator, deployment, owner_id, owners.get(owner_id, []), started
        )
        if row is None:
            status.error = "aborted: could not acquire the maintenance lease"
            logger.warning("user storage sweep aborted reason=lease_contention")
            return
        rows.append(row)
        status.accounts_done = len(rows)

    try:
        async with _lease(coordinator):
            # Under the lease too: the factory reset purges this table while
            # holding the exclusive lease, and an unguarded write here would
            # repopulate the cache moments after the purge emptied it.
            await asyncio.to_thread(plane.user_usage.replace_all, rows)
    except MaintenanceInProgressError:
        status.error = "aborted: maintenance started before the results were saved"
        logger.warning("user storage sweep aborted reason=blocked_before_write")
        return

    status.finished_at = utcnow()
    total = sum(row.total_bytes for row in rows)
    logger.info(
        "user storage sweep complete accounts=%d total_bytes=%d elapsed_s=%.1f",
        len(rows),
        total,
        (status.finished_at - started).total_seconds(),
    )


class _NullLease:
    """Used when no coordinator is bound — a test or documentation app."""

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *exc: object) -> None:
        return None


def _lease(coordinator: Any) -> Any:
    return _NullLease() if coordinator is None else coordinator.shared()


async def _measure_with_lease(
    coordinator: Any,
    deployment: Any,
    owner_id: str,
    project_ids: list[str],
    measured_at: datetime,
) -> Any:
    """One account, under the shared lease, retried on contention.

    ``None`` when the lease could not be had within the attempt budget — the
    caller aborts the whole sweep then, rather than skipping the account:
    ``replace_all`` drops rows absent from the new set, so a *successful-looking*
    sweep would silently reset those accounts to "not measured".
    """

    for attempt in range(_LEASE_ATTEMPTS):
        try:
            async with _lease(coordinator):
                return await asyncio.to_thread(
                    measure_one,
                    deployment,
                    owner_id,
                    project_ids,
                    measured_at=measured_at,
                )
        except MaintenanceInProgressError:
            # A transient exclusive holder (an account deletion, a cache purge)
            # is indistinguishable here from a deploy, so back off and look
            # again; the caller checks `admission_blocked` between accounts and
            # abandons the run properly when it really is a deploy.
            if attempt == _LEASE_ATTEMPTS - 1:
                return None
            await asyncio.sleep(_LEASE_BACKOFF_S)
    return None


async def sweep_forever(app: Any, stop: asyncio.Event) -> None:
    """The lifespan child. Races the stop event rather than parking on the
    request event: ``TaskGroup.__aexit__`` AWAITS its children, so a task
    blocked forever on a request that never comes would hang shutdown until
    systemd's stop timeout kills the process — skipping the worker reap and the
    control-plane close, and stalling every deploy.
    """

    state: SweepState = app.state.usage_sweep
    while not stop.is_set():
        try:
            await asyncio.wait_for(state.requested.wait(), timeout=2.0)
        except TimeoutError:
            continue
        state.requested.clear()
        try:
            await run_sweep(app, stop)
        except MaintenanceInProgressError:
            state.status.error = "interrupted by maintenance"
            logger.warning("user storage sweep aborted reason=maintenance")
        except Exception:
            # An exception escaping a TaskGroup child cancels its SIBLINGS and
            # unwinds the lifespan while the server is still serving. Measuring
            # disk is never worth that.
            logger.exception("user storage sweep failed")
            state.status.error = "failed; see the server logs"
        finally:
            state.status.running = False
