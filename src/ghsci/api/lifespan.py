"""The production app's lifespan: startup convergence, background upkeep, teardown.

Built by :func:`build_lifespan` for ``build_app``; a bare ``create_app`` (tests,
documentation) runs none of it. Everything here except the teardown is
**fail-open**: upkeep that fails is logged and retried on its next interval,
and must never tear down the API process or stop it starting.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import timedelta
from typing import Any

from fastapi import FastAPI

from ghsci.api.auth_dependencies import AuthRuntime
from ghsci.api.errors import MaintenanceInProgressError
from ghsci.api.region_thumbnails import fill_missing_region_thumbnails
from ghsci.api.usage_sweep import sweep_forever
from ghsci.auth.sessions import SESSION_SWEEP_INTERVAL_S, utcnow
from ghsci.auth.tokens import ENDED_TOKEN_RETENTION
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.manager import StorageManager
from ghsci.storage.sqlite.auth_store import AuthStore

# Module-level loggers only: see the NameError warning in ``ghsci.api.app`` —
# a function-local ``import logging`` shadows a closure's name.
_auth_log = logging.getLogger("ghsci.auth")
_cache_log = logging.getLogger("ghsci.cache")
_deletion_log = logging.getLogger("ghsci.deletion")
_link_keys_log = logging.getLogger("ghsci.gtfs.link_keys")
_recovery_log = logging.getLogger("ghsci.workflow.recovery")
_thumbnail_log = logging.getLogger("ghsci.api.region_thumbnails")
_fingerprint_log = logging.getLogger("ghsci.api.fingerprint_backfill")

#: How often each loop wakes to check for a stop, and the period of cache
#: retention. The auth store sweep runs every ``SESSION_SWEEP_INTERVAL_S``, which
#: the privacy notice states.
_TICK_S = 2.0
_CACHE_UPKEEP_INTERVAL_S = 900.0


async def _fail_open[T](
    log: logging.Logger, failure: str, func: Callable[..., T], *args: Any
) -> T | None:
    """``func(*args)`` on a worker thread; a failure is logged, not raised."""
    try:
        return await asyncio.to_thread(func, *args)
    except Exception:  # noqa: BLE001 - background upkeep is fail-open
        log.exception(failure)
        return None


async def _stopped(stop: asyncio.Event) -> bool:
    """Wait one tick for ``stop``; whether it was set."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=_TICK_S)
    except TimeoutError:
        return False
    return True


class _Every:
    """A period on the loop's clock, counted from when its work last finished."""

    def __init__(self, seconds: float) -> None:
        self._seconds = seconds
        self.restart()

    def due(self) -> bool:
        return asyncio.get_running_loop().time() >= self._next

    def restart(self) -> None:
        self._next = asyncio.get_running_loop().time() + self._seconds


def _sweep_auth_store(store: AuthStore, deployment: DeploymentConfig) -> None:
    now = utcnow()
    with store.repository() as repo:
        removed = repo.sweep_expired(now)
        # Handled access requests age out; PENDING ones never do — an
        # unanswered request is the queue, not litter.
        retired = repo.sweep_access_requests(
            handled_before=now
            - timedelta(days=deployment.auth.access_request_retention_days)
        )
        # Unaccepted and long expired. Accepted rows stay — they record who
        # vouched for whom.
        collected = repo.sweep_invites(
            expired_before=now - timedelta(days=deployment.auth.invite_retention_days)
        )
        # Revoked or expired a month ago: long enough for the token list to
        # say "expired", and for a refusal to say why.
        ended = repo.sweep_access_tokens(ended_before=now - ENDED_TOKEN_RETENTION)
    for count, message in (
        (retired, "auth sweep retired %d handled access request(s)"),
        (collected, "auth sweep collected %d expired invite(s)"),
        (ended, "auth sweep removed %d ended access token(s)"),
        (removed, "auth sweep removed %d expired records"),
    ):
        if count:
            _auth_log.info(message, count)


def build_lifespan(
    *,
    deployment: DeploymentConfig,
    manager: StorageManager,
    backend: GlobalBackend,
    auth_store: AuthStore | None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """The lifespan context for an app ``build_app`` composed over these handles.

    Everything else it needs it reads off ``app.state``, which ``build_app``
    finishes populating before the server starts the lifespan.
    """

    @asynccontextmanager
    async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
        stop = asyncio.Event()

        async def _reconcile_workflows() -> None:
            """Periodic safety sweep; callbacks remain the fast path."""

            cache_upkeep = _Every(_CACHE_UPKEEP_INTERVAL_S)
            session_sweep = _Every(SESSION_SWEEP_INTERVAL_S)
            while not await _stopped(stop):
                reconciler = getattr(app.state, "workflow_reconciler", None)
                if reconciler is not None:
                    # A transient failure is observable and retried on the
                    # next interval; it must not tear down the API process.
                    await _fail_open(
                        _recovery_log,
                        "periodic workflow reconciliation failed",
                        reconciler.periodically,
                    )
                if deployment.cache.enabled and cache_upkeep.due():
                    from ghsci.cache.maintenance import enforce_shared_cache_budget

                    await _fail_open(
                        _cache_log,
                        "periodic cache maintenance failed",
                        lambda: enforce_shared_cache_budget(
                            deployment.cache.dir,
                            app.state.control_plane.cache_catalog,
                            max_bytes=deployment.cache.loader_max_bytes,
                        ),
                    )
                    cache_upkeep.restart()
                if auth_store is not None and session_sweep.due():
                    # Expired sessions, consumed OAuth transactions and spent
                    # invite flows accumulate forever otherwise: nothing else
                    # deletes them, and every one of them is a row that once
                    # carried a credential fingerprint. Expiry is enforced on
                    # read, so this is hygiene rather than a security control —
                    # hence fail-open, on the same loop, in a thread (the store
                    # is sync).
                    await _fail_open(
                        _auth_log,
                        "periodic auth session sweep failed",
                        _sweep_auth_store,
                        auth_store,
                        deployment,
                    )
                    session_sweep.restart()

        async def _reconcile_deletions() -> None:
            """Durable deletion, on its own task rather than the workflow loop.

            A multi-gigabyte ``rmtree`` inside ``_reconcile_workflows`` would
            delay workflow recovery and every slow-lane task queued behind it,
            so this is a sibling task under the same ``TaskGroup`` — still no
            new scheduler.

            One durable stage per pass, under a **shared** maintenance lease so
            an exclusive operation (a factory reset) drains it rather than
            racing it. The claim is released every pass, so a crash leaves work
            claimable by the next boot instead of held by a dead process.
            """

            reconciler = getattr(app.state, "deletion_reconciler", None)
            if reconciler is None:  # a backend without a deletion ledger
                return
            recovered = await _fail_open(
                _deletion_log,
                "startup deletion claim recovery failed",
                reconciler.on_startup,
            )
            if recovered:
                _deletion_log.info(
                    "released %d deletion claim(s) from a previous boot", recovered
                )
            while not await _stopped(stop):
                coordinator = getattr(app.state, "maintenance", None)
                try:
                    if coordinator is None:
                        await asyncio.to_thread(reconciler.run_once)
                    else:
                        async with coordinator.shared():
                            await asyncio.to_thread(reconciler.run_once)
                except MaintenanceInProgressError:
                    # A reset or deploy owns the box. Skip this pass; the
                    # ledger is durable and the next one picks it up.
                    continue
                except Exception:
                    # Deletion is durable and retried from the ledger. A
                    # transient failure is recorded there and must not tear
                    # down the API process.
                    _deletion_log.exception("deletion reconciliation pass failed")

        await _converge_at_startup(app, backend=backend, auth_store=auth_store)

        try:
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(
                    _reconcile_workflows(), name="workflow-reconciliation"
                )
                tasks.create_task(
                    _reconcile_deletions(), name="deletion-reconciliation"
                )
                # Third child, same shape: it races `stop` rather than parking
                # on its request event, because TaskGroup.__aexit__ awaits
                # children and a task blocked forever would hang shutdown.
                tasks.create_task(sweep_forever(app, stop), name="usage-sweep")
                tasks.create_task(
                    _fill_region_thumbnails(app, backend), name="region-thumbnails"
                )
                try:
                    yield
                finally:
                    stop.set()
        finally:
            _teardown(app, manager=manager, backend=backend)

    return _lifespan


async def _fill_region_thumbnails(app: FastAPI, backend: GlobalBackend) -> None:
    """Thumbnails for projects prepared before they existed: one pass per start,
    in the background, never blocking or failing it."""
    control = getattr(app.state, "control_plane", None)
    if control is None:
        return
    drawn = await _fail_open(
        _thumbnail_log,
        "filling missing region thumbnails failed",
        fill_missing_region_thumbnails,
        control,
        backend.open_project_backend,
    )
    if drawn:
        _thumbnail_log.info("drew the region thumbnails of %d project(s)", drawn)


async def _converge_at_startup(
    app: FastAPI, *, backend: GlobalBackend, auth_store: AuthStore | None
) -> None:
    """Bring stored state to its current shape before the first request."""

    # Every TOTP secret bound to its user before the first request (plan
    # SEC-8): ciphertexts sealed before binding are re-sealed, and from then
    # on an unbound one is refused, so one copied from another user's row or
    # an old backup cannot open. Fail-open: if the sweep fails, unbound ones
    # stay accepted as before, rather than locking administrators out.
    totp_runtime: AuthRuntime | None = getattr(app.state, "auth_runtime", None)
    if totp_runtime is not None and auth_store is not None:

        def _bind_totp_secrets() -> int:
            with auth_store.repository() as repo:
                return totp_runtime.totp.rewrap_unbound(repo)

        bound = await _fail_open(
            _auth_log,
            "binding TOTP secrets to their users failed; unbound ones "
            "stay accepted until the next start",
            _bind_totp_secrets,
        )
        if bound:
            _auth_log.info("bound %d TOTP secret(s) to their users", bound)

    # Built-in example fixtures converge to their frozen definition on every
    # boot — the same "converge state to the desired shape at startup" job
    # the orphaned-run reconcile does, but here rather than beside it: the
    # drift check reads the config hash the materialized data was built
    # under off the CONTROL PLANE, which exists only inside this function.
    # With no plane the check returns None and never wipes, so a changed
    # definition would re-save the draft and leave stale results under it.
    #
    # Ungated on purpose: it is idempotent, cheap on the steady state, and
    # isolates each fixture so a broken factory logs instead of failing the
    # boot. `reconcile_orphaned_at_startup` is not the flag for it — that
    # one answers a different question, about lease evidence for in-flight
    # runs.
    from ghsci.api.builtin_examples import reconcile_builtin_examples

    control = getattr(app.state, "control_plane", None)
    await asyncio.to_thread(reconcile_builtin_examples, backend, control)

    # A link saved with its key before keys were kept apart (plan GTFS-5)
    # loses it here, before any request: sealed in the project's store, and
    # the project and the control plane's copy saved without it. Idempotent;
    # fail-open, as a save and a run keep the key out of anything new anyway.
    if control is not None:
        moved = await _fail_open(
            _link_keys_log,
            "moving timetable link keys out of the projects failed",
            lambda: app.state.gtfs_link_keys.move_out(
                backend.project_config, control.project_config
            ),
        )
        if moved:
            _link_keys_log.info(
                "moved the timetable link keys of %d project draft(s) "
                "out of their configuration",
                moved,
            )

    # Publications stamped before the phase fingerprints followed node
    # identities get the new encoding of the same build, so a project that was
    # up to date stays so. Idempotent; fail-open: a publication left as it was
    # reads as out of date, and its next run reuses what is unchanged.
    if control is not None:
        from ghsci.api.fingerprint_backfill import restamp_legacy_fingerprints

        restamped = await _fail_open(
            _fingerprint_log,
            "re-stamping phase fingerprints failed; those publications read as "
            "out of date until the next start",
            restamp_legacy_fingerprints,
            control,
        )
        if restamped:
            _fingerprint_log.info(
                "re-stamped the input fingerprint of %d publication(s)", restamped
            )


def _teardown(app: FastAPI, *, manager: StorageManager, backend: GlobalBackend) -> None:
    """Stop the workers, then close every store, in dependency order."""

    # Terminate — then kill — any live apply workers before releasing the
    # backend. A worker also self-exits when the API dies (it watches a
    # parent-liveness pipe, see worker_runner.spawn_worker), so this is the
    # fast path for a graceful stop; the watchdog covers crashes/kill -9.
    # The worker treats SIGTERM as a cooperative-cancel request and may not
    # exit, so escalate to SIGKILL after a short grace.
    app.state.worker_supervisor.shutdown()
    from ghsci.api.routes.gtfs import stop_downloads

    stop_downloads()
    from ghsci.cache import close_cache_services

    close_cache_services()
    close_tile_cache = getattr(app.state.map_tile_cache, "close", None)
    if callable(close_tile_cache):
        close_tile_cache()
    auth_runtime = getattr(app.state, "auth_runtime", None)
    oauth = getattr(auth_runtime, "oauth", None)
    if oauth is not None:
        try:
            oauth.close()
        except Exception:  # noqa: BLE001 - continue closing local stores
            _auth_log.exception("failed to close OAuth HTTP client")
    control = getattr(app.state, "control_plane", None)
    if control is not None:
        control.close()
    manager.close_auth_store()
    close = getattr(backend, "close", None)
    if callable(close):
        close()
