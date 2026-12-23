"""Phase launchers.

The join between the workflow model and the execution runtimes it drives
(ADR 0003 §16). A launcher's whole job is to start one phase and return —
every decision about *whether* it should start was made before it was called.

Deliberately built on the same ``launch_run`` the HTTP routes use, not beside
it. Two launch paths would drift, and the drift would be invisible until one of
them mishandled a spawn failure: the route path marks the owned run failed and
cleans up staged files, and a parallel implementation that forgot either would
leave a wedged run and a directory of orphaned uploads.

What a launcher does **not** do is decide the run's identity. The workflow
already pinned a configuration snapshot at creation, so the launcher resolves
against that rather than freezing a new one — otherwise a phase started an hour
after its workflow would run against whatever the draft had become in the
meantime, and the workflow's own record of what it ran would be wrong.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

from ghsci.launch.run_launcher import (
    ApplyPaths,
    LaunchContext,
    PhaseProgressBackend,
    owner_id_or_none,
    resolve_paths,
    should_use_worker,
)
from ghsci.loaders.builtins.kept_layers import kept_folder
from ghsci.principal import acting_as, current_principal
from ghsci.storage.ids import ProjectId
from ghsci.workflow.engine import LaunchRequest

_log = logging.getLogger("ghsci.workflow.launchers")

# Builds the pair of thunks launch_run needs for one phase. Kept as a callable
# rather than a class per phase: the difference between the two phases is which
# thunks they build, and nothing else.
ThunkFactory = Callable[..., tuple[Callable[[], Any], Callable[[], Any]]]


def from_kept_files(paths: ApplyPaths) -> ApplyPaths:
    """The folders of a run; the re-run of a snapshot reads the snapshot's files, and
    no upload. Here and not in ``resolve_paths``, which every map tile asks."""
    kept = kept_folder(paths.artifact_root)
    if kept is None:
        return paths
    return replace(paths, uploads_dir=kept, uploads_max_size_bytes=None)


class PhaseLaunchError(RuntimeError):
    """A phase could not be started.

    Raised rather than swallowed so the engine records it: it fails the phase
    and the workflow reports why, instead of leaving a phase durably ready with
    nothing running it and a workflow that looks merely slow.
    """


def make_launcher(
    *,
    context: LaunchContext,
    backend: Any,
    thunks_for: dict[str, ThunkFactory],
    progress_for: Callable[[Any, Any, bool], PhaseProgressBackend],
    principal_for: Callable[[ProjectId], str | None] | None = None,
) -> Callable[[LaunchRequest], None]:
    """Build the ``PhaseLauncherFn`` the engine calls.

    ``thunks_for`` maps a phase key to the factory that builds its
    ``build_job`` / ``build_orch`` pair. A phase with no factory raises rather
    than silently doing nothing — a launcher that quietly declines is a
    workflow that hangs.
    """

    def launch(request: LaunchRequest) -> None:
        project_id = ProjectId(UUID(request.workflow.project_id))
        owner = (
            principal_for(project_id)
            if principal_for is not None
            else current_principal()
        )
        with acting_as(owner):
            _launch(request)

    def _launch(request: LaunchRequest) -> None:
        factory = thunks_for.get(request.phase.phase_key)
        if factory is None:
            raise PhaseLaunchError(
                f"no launcher registered for phase {request.phase.phase_key!r}"
            )

        # The control plane stores ids as canonical text; the project tier's
        # NewType is over UUID. Converting here rather than widening the
        # NewType keeps the checker able to catch a genuinely wrong id.
        project_id = ProjectId(UUID(request.workflow.project_id))
        # The worker's sandbox is rooted at the OWNER's upload directory,
        # derived from the workflow's attribution (§6.2). The worker needs no
        # authorization — that happened at the API boundary — only a
        # correctly-rooted sandbox, so a path from another user's tree fails
        # inside the subprocess too. Pre-cutover workflows carry the literal
        # "api"/"workflow", which is not an owner id: `owner_id_or_none`
        # returns None for those and the legacy flat root is used.
        paths = from_kept_files(
            resolve_paths(
                context,
                project_id,
                current_principal() or owner_id_or_none(request.workflow.created_by),
            )
        )
        use_worker = should_use_worker(
            context.deployment, run_kind=request.phase.phase_key
        )
        # The worker replays its events through this, so a subprocess phase
        # records against its phase run rather than the retired run model.
        #
        # A subprocess phase does NOT advance the workflow when it reports
        # terminal; ``launch_run`` defers that to the supervisor's on_exit,
        # once the process has released the project database.
        progress = progress_for(request.workflow, request.phase, use_worker)
        build_job, build_orch = factory(
            context=context,
            backend=backend,
            paths=paths,
            workflow=request.workflow,
            phase=request.phase,
        )

        # Through the context's launcher rather than calling `launch_run`
        # directly: this is the one place a run is started, so it is the one place
        # an edition that runs applies on a worker pool has to substitute.
        orch = context.launcher().launch(
            context=context,
            backend=backend,
            use_worker=use_worker,
            project_id=project_id,
            build_job=build_job,
            build_orch=build_orch,
            progress_backend=progress,
        )
        if orch is not None:
            _dispatch_in_background(context.worker_supervisor, orch, request)
        _log.info(
            "launched phase %s for workflow %s (worker=%s)",
            request.phase.phase_key,
            request.workflow.id,
            use_worker,
        )

    return launch


def _dispatch_in_background(supervisor: Any, orch: Any, request: LaunchRequest) -> None:
    """Actually run an in-process phase.

    ``launch_run`` only *prepares* the orchestrator on this path — it builds the
    DAG, persists the tasks and marks the phase running, then returns. Something
    has to call ``dispatch()``, and the routes do it through
    the route's awaited dispatch on the event loop (since removed). This launcher has no event loop to
    borrow: ``advance`` is called from workflow creation, from a worker's reaper
    thread and from startup reconciliation, and only one of those is anywhere
    near a request.

    Missing this produced a phase that looked perfect and did nothing: 55 task
    rows, status running, zero attempts, forever. Nothing failed, because
    nothing ran.

    The lifespan-owned execution supervisor tracks this path. In production
    data preparation and indicators use a subprocess and the report phase runs
    here (it starts its own render subprocesses); small test apps deliberately
    run every phase here. Tracking it is load-bearing:
    SQLite must not close while ``dispatch`` can still write.
    """

    def run() -> None:
        try:
            with acting_as(principal):
                orch.dispatch()
        except Exception:
            # The orchestrator finalizes its own run on the way out, so the
            # phase is already terminal and the workflow already advanced.
            # Anything reaching here escaped that, and losing it silently would
            # leave a phase running with no explanation anywhere.
            _log.exception(
                "dispatching phase %s of workflow %s failed",
                request.phase.phase_key,
                request.workflow.id,
            )

    principal = current_principal()
    supervisor.submit_in_process(
        request.phase.id,
        run,
        name=f"phase-{request.phase.phase_key}-{request.phase.id}",
    )


__all__ = ["PhaseLaunchError", "ThunkFactory", "make_launcher"]
