"""Run-launch helpers shared by the apply + indicator-run routes.

The filesystem paths, the worker-vs-in-process decision, and the dispatch +
``Prefer: wait`` mechanics live here so neither route imports the other
(``indicators.py`` used to reach into ``projects.py`` for these). The route
keeps the route-specific bits (response shape, WorkerJob/Orchestrator setup);
this module owns the shared launch mechanics.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from ghsci.orchestration.events import OrchestrationEventBus
from ghsci.orchestration.lineage import LineageEmitter
from ghsci.orchestration.run_finalize import finalize_run
from ghsci.orchestration.worker_runner import WorkerSupervisor
from ghsci.settings.deployment import DeploymentConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import (
    GlobalBackend,
    OrchestrationProgressBackend,
)
from ghsci.storage.project_lease import ProjectDbHandoff
from ghsci.uploads import user_uploads_root

_log = logging.getLogger("ghsci.launch.run_launcher")


@dataclass(frozen=True)
class ApplyPaths:
    """Every deployment-derived filesystem location the apply/indicator path
    needs, resolved once per request. With no deployment bound (a test app that
    wires a backend directly via ``create_app(backend)`` without a deployment),
    the OS tempdir stands in and uploads/staging are disabled.

    - ``scratch_root``: parent under which the orchestrator materializes a
      per-run scratch subdirectory inside ``prepare()``. No filesystem I/O here.
    - ``artifact_root``: durable per-project root for loader-emitted files
      referenced from canonical rows; survives scratch TTL cleanup.
    - ``population_cache_dir``: shared across projects so the (large)
      per-country/tile population download happens once; the subprocess worker
      derives the same via ``deployment.cache.dir_for``.
    """

    uploads_dir: Path | None
    uploads_max_size_bytes: int | None
    staging_dir: Path | None
    population_cache_dir: Path
    gtfs_cache_dir: Path
    transitland_api_key: str | None
    cache_root: Path
    cache_catalog_path: Path | None
    scratch_root: Path
    artifact_root: Path
    data_root: Path | None = None
    """Storage root. Lets job construction express diagnostics paths RELATIVE to
    it, so an unauthenticated API response never discloses the host layout."""


def owner_id_or_none(created_by: str | None) -> str | None:
    """A ``created_by`` value that is genuinely an owner id, else ``None``.

    Attribution carried the literal ``"api"`` / ``"workflow"`` before §6.2, and
    pre-cutover rows still do. Those are not user ids: rooting an upload
    sandbox at ``uploads/u/api`` would invent a directory nobody owns, so they
    fall back to the legacy flat root instead.
    """

    if not created_by:
        return None
    try:
        UUID(created_by)
    except ValueError:
        return None
    return created_by


def resolve_paths(
    source: Any, project_id: ProjectId, owner_id: str | None = None
) -> ApplyPaths:
    """Resolve the per-request filesystem locations from the bound deployment
    (or the OS tempdir + disabled uploads when no deployment is bound)."""
    # Accepts a Request or a LaunchContext. Same misdiagnosis as launch_run:
    # this only ever wanted the deployment, and demanding a Request would
    # have kept the workflow engine out of a path it has every right to use.
    deployment = (
        source.deployment
        if isinstance(source, LaunchContext)
        else getattr(source.app.state, "deployment", None)
    )
    if deployment is None:
        tmp = Path(tempfile.gettempdir())
        return ApplyPaths(
            uploads_dir=None,
            uploads_max_size_bytes=None,
            staging_dir=None,
            population_cache_dir=Path("data") / "cache" / "population",
            gtfs_cache_dir=Path("data") / "cache" / "gtfs",
            transitland_api_key=None,
            cache_root=Path("data") / "cache",
            cache_catalog_path=None,
            scratch_root=tmp / "ghsci-scratch",
            artifact_root=tmp / "ghsci-artifacts" / str(project_id),
            data_root=tmp,
        )
    data_dir = Path(deployment.storage.data_dir)
    return ApplyPaths(
        # The subprocess worker is handed the OWNER's root (§6.1/§6.2), so a
        # path from another user's tree fails the sandbox inside the worker
        # too — the worker needs no authorization (that happened at the API
        # boundary), only a correctly-rooted sandbox.
        uploads_dir=(
            user_uploads_root(deployment.storage.uploads_dir, owner_id)
            if deployment.storage.uploads_dir is not None
            else None
        ),
        uploads_max_size_bytes=deployment.storage.uploads_max_size_bytes,
        staging_dir=data_dir / "staging",
        population_cache_dir=deployment.cache.dir_for("population"),
        gtfs_cache_dir=deployment.cache.dir_for("gtfs"),
        transitland_api_key=deployment.gtfs.transitland_api_key,
        # Cross-project Tier-1 cache root (``cache.dir``); each loader namespaces
        # under it (``cache.dir/osm`` etc.). ``cache.enabled=False`` disables
        # caching globally; loaders fall back to recompute when this is unused.
        cache_root=deployment.cache.dir,
        cache_catalog_path=data_dir / "global.sqlite",
        scratch_root=data_dir / "scratch",
        artifact_root=data_dir / "artifacts" / str(project_id),
        data_root=data_dir,
    )


def should_use_worker(
    deployment: DeploymentConfig | None, *, run_kind: str = "data_preparation"
) -> bool:
    """Whether the run dispatches in a separate worker process.

    Kind-aware by design:

    - **data preparation / partial data preparation / indicator computation** →
      subprocess (when ``executor.apply_in_subprocess``, the production default):
      the geospatial/analytical stack is native and a fatal error must fail one
      phase, not the API process;
      (DuckDB-spatial/GDAL/GEOS/PROJ/PyOsmium/OSMnx/rasterio/Arrow), so it runs in its own
      process — a crash fails only that run, not the API. An apply rebuilds the map
      anyway, so the Explore "building" state (not live layers) is what's wanted.

      The API intentionally avoids opening the project database during the
      phase. Layers whose database is exclusively owned by the worker are
      temporarily unavailable rather than risking a process-wide native crash.

    The in-process path is also the TEST/DEV seam — a test app with no bound
    deployment has no deployment, and loader-chain-stub tests set
    ``apply_in_subprocess=False``."""
    if deployment is None or not deployment.executor.apply_in_subprocess:
        return False
    return run_kind in (
        "data_preparation",
        "partial_data_preparation",
        "indicator_computation",
    )


def parse_wait_seconds(prefer: str | None) -> float:
    """Parse the RFC 7240 ``Prefer: wait=N`` token. Returns 0.0 when absent or
    unparseable. Used (notably by tests) to block until the run terminates so
    polling isn't required for deterministic assertions."""
    if not prefer:
        return 0.0
    for tok in (t.strip() for t in prefer.split(",")):
        if tok.startswith("wait="):
            try:
                return max(0.0, min(300.0, float(tok.removeprefix("wait="))))
            except ValueError:
                return 0.0
    return 0.0


async def dispatch_and_wait(
    *,
    run_row: Any,
    use_worker: bool,
    handle: Any,
    orch: Any,
    backend: GlobalBackend,
    wait_s: float,
    gate: Any,
) -> str:
    """Dispatch the prepared run off the event loop and optionally block up to
    ``wait_s`` seconds for a terminal status (RFC 7240 ``Prefer: wait``).

    Returns the final run status — which may still be pending/running on a
    timed-out wait; the run is always reachable via ``GET /runs/{id}``. Worker
    path: await the handle's blocking Event OFF the event loop, then re-read the
    run row if it didn't report terminal. In-process path: shield the executor
    future so a short wait can't strand the run by cancelling a not-yet-started
    dispatch (Codex M6 review #6).
    """
    loop = asyncio.get_running_loop()
    final_status: str = run_row.status
    if use_worker:
        if wait_s > 0 and handle is not None:
            done = await loop.run_in_executor(None, handle.wait, wait_s)
            if done and handle.terminal_status is not None:
                final_status = handle.terminal_status
            else:
                try:
                    run = await gate.run(
                        lambda: backend.run.get(run_row.id), label="dispatch:refresh"
                    )
                    final_status = run.status
                except Exception:
                    pass
    else:
        dispatch_future = loop.run_in_executor(None, orch.dispatch)
        if wait_s > 0:
            try:
                terminal = await asyncio.wait_for(
                    asyncio.shield(dispatch_future), timeout=wait_s
                )
                final_status = terminal.status
            except TimeoutError:
                pass
    return final_status


def _project_handoff(context: Any, project_id: ProjectId) -> ProjectDbHandoff | None:
    """Claim the project database on behalf of the worker about to be spawned.

    ``None`` when the app carries no deployment — bare test apps assemble a
    launcher without one, and they have no real project files to protect.

    ``None`` too on any backend but DuckDB. The claim is a file lock guarding
    DuckDB's one-writer-per-file rule, and on Postgres there is no file: the
    worker talks to the same server the API does, and duplicate-run refusal is
    the run launcher lock's job. Before this guard, a Postgres deployment still
    claimed the (unused) project file on every launch — and a relaunch died
    with ``ProjectDbBusy`` against the API's own leftover claim, on a database
    nothing was going to open.

    A ``ProjectDbBusy`` here means somebody already owns this project, which is a
    genuine refusal to start a second worker on it, so it propagates: the caller's
    handler records the run as failed to spawn, which is exactly what happened.
    """
    deployment = getattr(context, "deployment", None)
    if deployment is None or deployment.storage.backend != "duckdb":
        return None
    from ghsci.storage.duckdb.backend import _resolve_project_path

    handoff = ProjectDbHandoff(_resolve_project_path(deployment, project_id))
    handoff.acquire()
    return handoff


def fail_owned_run(
    backend: GlobalBackend,
    run_row: Any,
    label: str,
    exc: Exception,
    *,
    cleanup: Callable[[], None] | None = None,
) -> None:
    """Mark the owned run ``failed`` (best-effort) when a Phase-5 setup/spawn step
    raises before dispatch, so it doesn't strand ``pending`` until startup
    reconciliation; ``cleanup`` (e.g. unlink staged uploads) runs afterward.
    Shared by both run-launching routes so the failure path can't drift.

    Pre-dispatch, so there is no event bus yet (``bus=None``): :func:`finalize_run`
    does just the durable best-effort ``complete_run`` here — the same terminal
    write the orchestrator + worker supervisor use (on failure it strands
    ``pending`` until startup reconciliation, logged there).

    ``run_row`` is ``None`` on the workflow path, where the phase run is the
    execution record and the engine fails it from the re-raised exception. There
    is nothing to mark here, and marking it anyway is worse than doing nothing:
    dereferencing the absent row raises out of the failure handler and replaces
    the real setup error with an ``AttributeError``. Cleanup still runs — the
    staged files exist whether or not a run row does."""
    if run_row is not None:
        finalize_run(
            run_repo=backend.run,
            bus=None,
            run_id=run_row.id,
            status="failed",
            error=f"{label}: {type(exc).__name__}: {exc}",
        )
    if cleanup is not None:
        cleanup()


class PhaseProgressBackend(OrchestrationProgressBackend, Protocol):
    """Where a workflow-driven phase reports progress.

    Declared here rather than beside the storage ports because ``advance_now``
    is not a storage concern — it is how the thing that owns the phase learns
    the phase finished. Stated at all because this parameter was ``Any``, and
    that is what let a progress backend missing a method the crash path needed
    reach the supervisor unchecked.
    """

    def advance_now(self) -> None:
        """Fire the owner's advancement hook, after a terminal write."""
        ...


@dataclass(frozen=True)
class LaunchContext:
    """Everything launching a run needs from the application.

    ``launch_run`` used to take a FastAPI ``Request``, which read like a
    coupling to HTTP and was not one: every access was ``request.app.state.*``,
    i.e. process-lifetime objects that exist long before any request arrives.

    That distinction is what lets the workflow engine launch a phase. Only one
    of its three callers has a request — the route — while ``advance()`` after a
    phase completes and startup reconciliation have none, and a launcher that
    demanded one would have forced them into a second execution path. Which is
    the one thing this architecture exists to prevent.
    """

    worker_supervisor: WorkerSupervisor | None
    """``None`` on an app assembled without one (a bare ``create_app``).

    Optional rather than required because ``from_app_state`` tolerates a partial
    test app, and typed rather than ``Any`` because the worker path is the one
    place a missing method goes unnoticed — it runs on a reader thread, inside a
    best-effort ``except``."""
    event_bus: OrchestrationEventBus | None = None
    deployment: DeploymentConfig | None = None
    lineage_emitter: LineageEmitter | None = None
    """The process's run-lineage emitter, shared by in-process phases.

    Shared rather than rebuilt for the same reason ``event_bus`` is: there is
    one per process, the composition root already built it, and a second one
    would be a second open file appender writing the same stream. The
    subprocess worker builds its own only because it cannot reach this one."""

    run_launcher: RunLauncher | None = None
    """How runs are started, or ``None`` for this process's own subprocesses.

    ``None`` rather than a default instance because the field is read through
    :meth:`launcher`, and a mutable default on a dataclass shared by every launch
    would be one object the composition root did not choose. An edition that runs
    applies elsewhere binds its own on ``app.state.run_launcher``."""

    def launcher(self) -> RunLauncher:
        """The launcher to start this run with; local subprocesses by default.

        Defaulting here rather than at construction keeps a context built by
        ``from_app_state`` on a partial test app working exactly as it did before
        this seam existed."""
        return self.run_launcher or LocalRunLauncher()

    @classmethod
    def from_app_state(cls, state: Any) -> LaunchContext:
        """Read the context off ``app.state``, tolerating a partial test app.

        The same defensive read the rest of this module already uses: an app
        wired via ``create_app(backend)`` binds no deployment, and the right
        answer there is "no ceiling", not a made-up one.
        """

        return cls(
            worker_supervisor=getattr(state, "worker_supervisor", None),
            event_bus=getattr(state, "event_bus", None),
            deployment=getattr(state, "deployment", None),
            lineage_emitter=getattr(state, "lineage_emitter", None),
            run_launcher=getattr(state, "run_launcher", None),
        )


class RunLauncher(Protocol):
    """How a prepared run is started. P0 seam 2 of ADR 0007.

    The community edition starts runs as crash-isolated local subprocesses. A
    hosted edition enqueues them onto a job queue instead, so that applies run on a
    worker pool rather than inside the API process — the same run, a different
    place to put it.

    The port is deliberately the LAUNCH TAIL, not "run this analysis": everything
    before it (resolving paths, deciding the worker path, building the orchestrator
    or the job) is edition-independent and must not be duplicated per adapter. What
    differs is only where the work is placed.

    Known limit, recorded rather than designed around: today's caller starts a run
    and then awaits it. A queue adapter turns that into enqueue-and-poll, which is
    a real change to the caller's control flow and not a config flip — see
    ``docs/architecture/v2/README.md`` §5.7, which budgets it for a later phase.
    Extracting the seam now is what makes that change local when it comes.
    """

    def launch(
        self,
        *,
        context: LaunchContext,
        backend: GlobalBackend,
        run_row: Any,
        use_worker: bool,
        project_id: ProjectId,
        build_job: Callable[[], Any],
        build_orch: Callable[[], tuple[Any, Any]],
        cleanup: Callable[[], None] | None = None,
        progress_backend: PhaseProgressBackend | None = None,
    ) -> tuple[Any, Any, Any]:
        """Start the run. See :func:`launch_run` for the argument contract."""
        ...


class LocalRunLauncher:
    """Starts runs in this process's own subprocess supervisor — today's behaviour.

    A thin delegation to :func:`launch_run` on purpose: the function keeps its
    callers and its tests, and this adapter adds no logic that could drift from it.
    """

    def launch(
        self,
        *,
        context: LaunchContext,
        backend: GlobalBackend,
        run_row: Any,
        use_worker: bool,
        project_id: ProjectId,
        build_job: Callable[[], Any],
        build_orch: Callable[[], tuple[Any, Any]],
        cleanup: Callable[[], None] | None = None,
        progress_backend: PhaseProgressBackend | None = None,
    ) -> tuple[Any, Any, Any]:
        return launch_run(
            context=context,
            backend=backend,
            run_row=run_row,
            use_worker=use_worker,
            project_id=project_id,
            build_job=build_job,
            build_orch=build_orch,
            cleanup=cleanup,
            progress_backend=progress_backend,
        )


_RUN_LAUNCHERS: dict[str, Callable[[], RunLauncher]] = {}


def register_run_launcher(name: str, factory: Callable[[], RunLauncher]) -> None:
    """Register ``name`` as a selectable ``queue.backend``.

    Refuses a duplicate for the same reason the storage registry does: two
    launchers under one key would make where runs execute depend on import order,
    and would fail silently.
    """
    if name in _RUN_LAUNCHERS:
        raise ValueError(f"run launcher {name!r} is already registered")
    _RUN_LAUNCHERS[name] = factory


def registered_run_launchers() -> tuple[str, ...]:
    """Every currently selectable run-launcher name, sorted."""
    return tuple(sorted(_RUN_LAUNCHERS))


def build_run_launcher(name: str) -> RunLauncher:
    """The launcher ``name`` selects, or a ``ValueError`` naming what exists.

    Validated at startup rather than at first launch: a deployment configured for
    a launcher that never registered should refuse to start, not accept an apply
    and fail once someone is waiting on it.
    """
    factory = _RUN_LAUNCHERS.get(name)
    if factory is None:
        raise ValueError(
            f"unknown queue backend {name!r}; "
            f"registered: {', '.join(registered_run_launchers()) or '(none)'}. "
            "A launcher is selectable only once its edition has registered it — "
            "see docs/adr/0007-two-editions-duckdb-and-postgis.md"
        )
    return factory()


register_run_launcher("local", LocalRunLauncher)


def launch_run(
    *,
    context: LaunchContext,
    backend: GlobalBackend,
    run_row: Any,
    use_worker: bool,
    project_id: ProjectId,
    build_job: Callable[[], Any],
    build_orch: Callable[[], tuple[Any, Any]],
    cleanup: Callable[[], None] | None = None,
    progress_backend: PhaseProgressBackend | None = None,
) -> tuple[Any, Any, Any]:
    """Shared launch tail for the apply + indicator-run routes, so the two paths
    can never drift.

    Either spawns + tracks a crash-isolated worker (``use_worker``) or builds +
    prepares an in-process ``Orchestrator``; on a setup/spawn failure it marks the
    owned run failed (best-effort, then ``cleanup``) and re-raises. Returns
    ``(orch, handle, run_row)`` for :func:`dispatch_and_wait` — exactly one of
    ``orch`` / ``handle`` is non-``None``; ``run_row`` is the (in-process:
    prepared) row.

    The route supplies the kind-specific thunks: ``build_job`` returns the
    ``WorkerJob`` (worker path); ``build_orch`` opens/resolves then builds +
    ``prepare``s the ``Orchestrator``, returning ``(orch, prepared_run_row)``
    (in-process path). The worker handle-release, supervisor spawn, and
    best-effort failure marking are identical and owned here."""
    if use_worker:
        # Same defensive read the rest of this module uses: a test app wired
        # with create_app(backend) has no deployment bound, and no ceiling is
        # the right default there rather than an arbitrary one.
        _deployment = context.deployment
        _timeout_s = (
            float(_deployment.executor.run_timeout_s) or None
            if _deployment is not None
            else None
        )
        _resource_budget = None
        if _deployment is not None:
            from ghsci.orchestration.resource_budget import WorkerResourceBudget

            executor = _deployment.executor
            _resource_budget = WorkerResourceBudget(
                memory_bytes=executor.worker_memory_limit_bytes,
                scratch_bytes=executor.worker_scratch_limit_bytes,
                poll_interval_s=executor.resource_poll_interval_s,
            )
        try:
            supervisor = context.worker_supervisor
            if supervisor is None:
                # Previously an AttributeError on ``None``, which reached the
                # failure handler as the run's recorded reason. Naming it says
                # what is actually wrong: this app was assembled without the
                # thing that owns worker processes, so nothing could have run.
                raise RuntimeError(
                    "the subprocess path needs a worker supervisor; this app was "
                    "assembled without one"
                )
            # Built BEFORE the handle is released: it needs no project database,
            # and a job that fails to build should not have cost us the handle.
            # NOTHING inside the claim below may open the project database.
            job = build_job()
            # The claim that closes the release-then-spawn window for good.
            #
            # Releasing the cached handle hands the project database to nobody
            # until the worker opens it, and a read landing in that gap re-opens
            # it read-write in the API and caches it — which is what then makes
            # the worker's exclusive open fail and kills the ingest. `reserve`
            # already made in-process readers wait, but only the ones that
            # remembered to ask; this claim is a real cross-process lock, so a
            # reader that never heard of the supervisor is refused too.
            #
            # It is taken BEFORE the handle is dropped and handed to the child by
            # descriptor inheritance, so ownership is continuous from before we
            # let go until after the worker is gone — and dies with the worker
            # whatever kills it. See ProjectDbHandoff.
            handoff = _project_handoff(context, project_id)
            spawned = False
            try:
                with supervisor.reserve(job.run_id):
                    # Release any cached project-DB handle so the worker can open
                    # the project DB read-write exclusively (single-writer/file).
                    backend.close_project_backend(project_id)
                    handle = supervisor.spawn(
                        job,
                        # Where the worker's replayed events LAND. Distinct from
                        # ``backend``, which is used above for project-handle
                        # lifecycle: a workflow-driven phase reports progress to
                        # its phase run, and passing the global tier here would
                        # file the worker's whole DAG under the retired model.
                        backend=progress_backend or backend,
                        bus=context.event_bus,
                        timeout_s=_timeout_s,
                        resource_budget=_resource_budget,
                        # The claim travels to the child here. Python keeps no
                        # object for an inherited descriptor, so the worker needs
                        # to know nothing about it.
                        inherit_fds=(
                            (handoff.fd,)
                            if handoff is not None and handoff.fd is not None
                            else ()
                        ),
                        # After the process is REAPED, not when it reports
                        # terminal. Between those two moments it still holds the
                        # project database's exclusive writer lock, and everything
                        # advancement does next needs that database — publication
                        # writes the marker into it, and the next phase opens it.
                        on_exit=(
                            (lambda _handle: progress_backend.advance_now())
                            if progress_backend is not None
                            else None
                        ),
                    )
                    spawned = True
            finally:
                if handoff is not None:
                    # detach, NOT release. Both descriptors refer to one open file
                    # description, so LOCK_UN here would drop the claim for the
                    # running child too and silently reopen the race this exists
                    # to close. On the failure branch nobody inherited it, so a
                    # real release is both correct and necessary — leaving it held
                    # would wedge the project until this process exits.
                    handoff.detach() if spawned else handoff.release()
        except Exception as exc:
            fail_owned_run(backend, run_row, "worker_spawn", exc, cleanup=cleanup)
            raise
        return None, handle, run_row
    try:
        orch, run_row = build_orch()
    except Exception as exc:
        fail_owned_run(backend, run_row, "phase5_setup", exc, cleanup=cleanup)
        raise
    return orch, None, run_row


__all__ = [
    "ApplyPaths",
    "LocalRunLauncher",
    "RunLauncher",
    "build_run_launcher",
    "register_run_launcher",
    "registered_run_launchers",
    "dispatch_and_wait",
    "fail_owned_run",
    "launch_run",
    "parse_wait_seconds",
    "resolve_paths",
    "should_use_worker",
]
