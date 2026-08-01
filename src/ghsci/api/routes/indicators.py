"""``/api/v1/projects/{project_id}/indicators`` endpoints.

Indicator computation is a separate pipeline from ingestion: data-preparation runs
are ingest-only (loader chain, no indicator tasks), and this module's
``POST …/indicators/run`` launches a ``kind="indicator_computation"`` run that
computes every schedulable indicator against the project's already-ingested
curated data. The run references the **last successful ingest's** immutable
config snapshot — no new snapshot is created.

Idempotency mirrors data preparation's project-level guard: a second POST while an
indicator run is in flight returns the existing run (202); any other
in-flight run for the project is a 409 conflict.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel, ConfigDict

from ghsci._hashing import tagged_digest
from ghsci.api.analysis_state import AnalysisStateService
from ghsci.api.dependencies import ProjectConfigRepoDep, get_db_gate
from ghsci.api.errors import (
    InFlightConfigConflictError,
    IngestRequiredError,
    NoSchedulableIndicatorsError,
)
from ghsci.api.project_db import open_project_backend_or_404, project_db_locked

# Shared run-launch plumbing (deployment-derived paths, worker gate,
# Prefer: wait, dispatch) lives in api.run_launcher so the two run-launching
# routes can never drift and neither imports the other.
from ghsci.api.run_launcher import (
    LaunchContext,
    dispatch_and_wait,
    launch_run,
    parse_wait_seconds,
    resolve_paths,
    should_use_worker,
)
from ghsci.code_version import code_version
from ghsci.indicators import indicator_registry
from ghsci.indicators.planner import catalog_execution_order
from ghsci.orchestration import Orchestrator
from ghsci.orchestration.resolver import resolve_indicator_run_args
from ghsci.orchestration.worker_ipc import WorkerJob
from ghsci.settings import ProjectConfig, StreetNetworkConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.run import TERMINAL_RUN_STATUSES

router = APIRouter(prefix="/api/v1/projects", tags=["indicators"])


class IndicatorRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    snapshot_id: UUID
    """The ingest snapshot the indicators are computed against."""
    run_id: UUID
    status: str
    indicator_count: int
    """How many indicator tasks the run schedules."""


class IndicatorListItem(BaseModel):
    """One catalog indicator + its computed status for this project.

    Carries the indicator's ``parameters_schema`` (JSON Schema from its Pydantic
    parameter model) so the web UI can render a per-indicator config form. The
    catalog is a single unified set — the legacy/modern method choice is a
    *parameter* on each slug, not a separate ``__legacy`` twin. The current
    per-project override/disabled *values* are NOT here — the UI reads those from
    its own project draft (``config.indicators``)."""

    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str
    description: str | None = None
    category: str | None = None
    result_grain: str
    computation_kind: str
    value_type: str
    unit: str | None = None
    execution_order: int
    """This indicator's position in the run (topological) order — producers before
    the composites/rollups that consume them. The UI sorts by this so the displayed
    order matches the order indicators actually compute in."""
    parameters_schema: dict[str, Any] = {}
    """JSON Schema (2020-12) of the indicator's parameter model — empty ``{}``
    for indicators that take no parameters. The UI generates a config form from
    this; an override is validated during data preparation."""
    computed: bool
    result_set_id: UUID | None = None
    completed_at: datetime | None = None
    network_mode: str | None = None


class IndicatorListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[IndicatorListItem]
    ingested: bool
    """Whether the project has a successful ingest to compute against."""
    network_mode: str
    """The travel-mode dimension the computed statuses were looked up for
    (the last successful ingest's ``street_network.profile``; before any
    ingest, the draft's profile — or the config default — fresh data preparation
    would use)."""


def _indicator_identity(config_hash: str) -> str:
    """Identity hash for an indicator-computation run, derived from the ingest
    snapshot's ``config_hash`` under a distinct prefix so it can never
    collide with (or replay against) a data-preparation identity."""
    return tagged_digest("indicator", config_hash)


def _draft_profile_or_default(draft: dict[str, object] | None) -> str:
    """The travel-mode profile fresh data preparation would use: the saved draft's
    ``street_network.profile`` when present and a registered profile (the
    draft is permissive partial JSON — validate before trusting), else the
    ``StreetNetworkConfig`` default."""
    from typing import get_args

    from ghsci.settings.street_network import NetworkProfile

    section = (draft or {}).get("street_network")
    profile = section.get("profile") if isinstance(section, dict) else None
    if isinstance(profile, str) and profile in get_args(NetworkProfile):
        return profile
    return StreetNetworkConfig().profile


@router.get("/{project_id}/indicators", status_code=status.HTTP_200_OK)
async def list_indicators(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> IndicatorListResponse:
    """The project's indicator catalog joined with computed status.

    The catalog is the in-process indicator registry, so the list is ALWAYS
    readable — including while an indicator run holds the project DB. ``computed``
    reflects a current succeeded result_set under the last ingest's travel mode;
    that status is read from the (per-project) DB only when no run is in flight.
    During a run the DB is locked, so ``computed`` reads ``false`` and the run's
    live task progress conveys status instead — the listing never 409s (reading
    the catalog must not depend on the compute being idle)."""

    def _build() -> IndicatorListResponse:
        backend = request.app.state.backend
        pid = ProjectId(project_id)
        repo.get_project(pid)  # → 404 not_found if absent

        analysis_service = AnalysisStateService(backend)
        ingest = analysis_service.latest_current_ingestion(pid, fingerprint=None)
        network_mode: str
        if ingest is not None:
            snapshot = repo.get_snapshot(ingest.config_snapshot_id)
            config = ProjectConfig.model_validate_json(snapshot.config_json)
            network_mode = config.street_network.profile
        else:
            # No ingest yet → the mode a fresh apply WOULD use: the saved draft's
            # profile when present and valid (the draft is permissive partial
            # JSON), else the config default — never a hardcoded literal that can
            # drift from StreetNetworkConfig.
            network_mode = _draft_profile_or_default(repo.get_draft(pid))

        # Catalog straight from the registry (no project-DB read) so the list never
        # depends on the per-project lock.
        defs = [
            d
            for d in indicator_registry.to_manifest().definitions
            if d.status == "active"
        ]
        # slug → run-order rank, so the UI can sort by execution order (producers before
        # the composites/rollups that consume them) instead of alphabetically.
        exec_rank = {slug: i for i, slug in enumerate(catalog_execution_order())}

        # Computed status needs the per-project DB. Read it whenever the DB is readable —
        # i.e. unless a SUBPROCESS (ingest) holds it. An in-process compute shares the
        # API connection (MVCC), so we read its committed result-sets as it progresses;
        # only during an apply is status momentarily unknown (the catalog still lists).
        result_sets: dict[str, Any] = {}
        # ``computed`` reflects whether a current succeeded result_set EXISTS for the
        # indicator (under the last ingest's travel mode) — independent of draft
        # freshness. (Draft-vs-snapshot staleness is a separate, project-level concern
        # surfaced by AnalysisStateService; gating ``computed`` on it wrongly read
        # ``false`` for an apply-only flow that never saved a draft, even though the
        # result_sets were persisted.) Read whenever there is an ingest to have
        # computed against and the DB is readable — an ingest subprocess holds the
        # lock; an in-process compute shares the API connection (MVCC).
        if ingest is not None and not project_db_locked(request, project_id):
            project_backend = open_project_backend_or_404(request, project_id)
            project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
            # One query over the deduped serving view (was an N+1 per-slug loop) — cheap
            # enough to poll live, so the frontend can track computed status during a run.
            result_sets = (
                project_backend.indicator_result.current_succeeded_sets_by_slug(
                    network_mode=network_mode,
                    scenario_id=None,
                )
            )

        items: list[IndicatorListItem] = []
        for d in defs:
            rs = result_sets.get(d.slug)
            items.append(
                IndicatorListItem(
                    slug=d.slug,
                    name=d.name,
                    description=d.description,
                    category=d.category,
                    result_grain=d.result_grain,
                    computation_kind=d.computation_kind,
                    value_type=d.value_type,
                    unit=d.unit,
                    execution_order=exec_rank.get(d.slug, len(exec_rank)),
                    parameters_schema=d.parameters_json,
                    computed=rs is not None,
                    result_set_id=rs.id if rs is not None else None,
                    completed_at=rs.completed_at if rs is not None else None,
                    network_mode=rs.network_mode if rs is not None else None,
                )
            )
        return IndicatorListResponse(
            items=items,
            ingested=ingest is not None,
            network_mode=network_mode,
        )

    return await get_db_gate(request).run(_build, label="indicators:list")


@router.post(
    "/{project_id}/indicators/run",
    status_code=status.HTTP_202_ACCEPTED,
    responses={202: {"model": IndicatorRunResponse}},
)
async def run_indicators(
    project_id: UUID,
    repo: ProjectConfigRepoDep,
    request: Request,
) -> Response:
    """Launch an ``indicator_computation`` run against the last successful ingest.

    - 409 ``ingest_required`` when nothing has been ingested yet.
    - 202 idempotent replay when the same indicator run is already in flight.
    - 409 ``in_flight_config_conflict`` when any *other* run is in flight.
    - 422 ``no_schedulable_indicators`` when the ingested state satisfies no
      registered indicator's inputs (no run row is opened).
    """
    backend = request.app.state.backend
    gate = request.app.state.db_gate
    pid = ProjectId(project_id)

    def _load() -> Any:
        repo.get_project(pid)  # → 404 not_found if absent
        ingest = backend.run.latest_succeeded(pid, kind="data_preparation")
        if ingest is None:
            raise IngestRequiredError(str(pid))
        return repo.get_snapshot(ingest.config_snapshot_id)

    snapshot = await gate.run(_load, label="indicators:load")
    config = ProjectConfig.model_validate_json(snapshot.config_json)
    identity = _indicator_identity(snapshot.config_hash)

    def _existing_run_response(existing: Any) -> Response:
        slugs = existing.intent_json.get("indicator_slugs", [])
        return _run_response(
            request,
            snapshot_project_id=snapshot.project_id,
            snapshot_id=snapshot.id,
            run_id=existing.id,
            run_status=existing.status,
            indicator_count=len(slugs),
        )

    def _check_in_flight(existing: Any) -> Response:
        """Same identity → idempotent 202 replay; different → 409."""
        if existing.intent_json.get("identity_hash") == identity:
            return _existing_run_response(existing)
        raise InFlightConfigConflictError(
            in_flight_run_id=str(existing.id),
            in_flight_config_hash=existing.intent_json.get("identity_hash"),
            request_config_hash=identity,
        )

    # Pre-flight in-flight check (cheap; the atomic open below re-checks).
    existing = await gate.run(
        lambda: backend.run.find_in_flight(pid, scenario_id=None),
        label="indicators:preflight",
    )
    if existing is not None:
        return _check_in_flight(existing)

    # Resolve schedulability BEFORE opening a run row: an empty set is a
    # client-visible 422, not a failed run. The probes are short reads
    # against the project DB (safe — no run is in flight).
    deployment = getattr(request.app.state, "deployment", None)
    paths = resolve_paths(request, pid)

    def _resolve_and_open() -> tuple[Any, Any, Any, bool]:
        project_backend = backend.open_project_backend(pid)
        project_backend.indicator_catalog.sync(indicator_registry.to_manifest())
        ind_args = resolve_indicator_run_args(config, project_backend)
        if not ind_args.indicator_slugs:
            raise NoSchedulableIndicatorsError(str(pid))
        run_row, was_opened = backend.run.open_run_if_none_in_flight(
            project_id=pid,
            config_snapshot_id=snapshot.id,
            kind="indicator_computation",
            intent_json={
                "source": "api",
                "identity_hash": identity,
                "indicator_slugs": list(ind_args.indicator_slugs),
            },
            scenario_id=None,
            created_by="api",
            code_version=code_version(),
            trace_context=request.state.traceparent,
        )
        return project_backend, ind_args, run_row, was_opened

    project_backend, ind_args, run_row, was_opened = await gate.run(
        _resolve_and_open, label="indicators:resolve-open"
    )
    if not was_opened:
        # Race loser: someone opened a run between the pre-flight and here.
        return _check_in_flight(run_row)

    use_worker = should_use_worker(deployment, run_kind="indicator_computation")

    def _build_job() -> WorkerJob:
        assert deployment is not None
        return WorkerJob(
            run_id=run_row.id,
            project_id=pid,
            config_snapshot_id=snapshot.id,
            run_kind="indicator_computation",
            config_json=config.model_dump_json(),
            deployment_json=deployment.model_dump_json(),
            scratch_dir=str(paths.scratch_root),
            data_dir=str(paths.data_root) if paths.data_root else None,
            artifact_dir=str(paths.artifact_root),
            code_version=code_version(),
            created_by="api",
            trace_context=request.state.traceparent,
        )

    def _build_orch() -> tuple[Orchestrator, Any]:
        # In-process (indicator_computation) so the API can read the project DB
        # concurrently (MVCC) — the Explore map stays readable while indicators
        # compute. Reuses the project_backend opened for the pre-resolve.
        orch = Orchestrator(
            global_backend=backend,
            project_backend=project_backend,
            project_id=pid,
            config_snapshot_id=snapshot.id,
            scratch_dir=paths.scratch_root,
            artifact_dir=paths.artifact_root,
            code_version=code_version(),
            loader_classes=[],
            indicator_slugs=ind_args.indicator_slugs,
            sources={},
            params_by_role={},
            params_by_slug=ind_args.params_by_slug,
            disabled_slugs=set(ind_args.disabled_slugs),
            indicator_max_workers=(
                deployment.executor.indicator_workers if deployment else 1
            ),
            network_mode=ind_args.network_mode,
            created_by="api",
            trace_context=request.state.traceparent,
            event_bus=request.app.state.event_bus,
            lineage_emitter=request.app.state.lineage_emitter,
        )
        return orch, orch.prepare(run_row=run_row)

    # Worker-vs-in-process launch + best-effort fail-marking is shared with the
    # apply route (run_launcher.launch_run) so the two paths can't drift. An
    # indicator_computation run uses the in-process path (shared API connection) by
    # default; ``should_use_worker`` returns False for this kind.
    orch, handle, run_row = await gate.run(
        lambda: launch_run(
            context=LaunchContext.from_app_state(request.app.state),
            backend=backend,
            run_row=run_row,
            use_worker=use_worker,
            project_id=pid,
            build_job=_build_job,
            build_orch=_build_orch,
        ),
        label="indicators:launch",
    )

    # ---- Dispatch + optional Prefer: wait (mirrors apply) ----
    wait_s = parse_wait_seconds(request.headers.get("prefer"))
    final_status = await dispatch_and_wait(
        run_row=run_row,
        use_worker=use_worker,
        handle=handle,
        orch=orch,
        backend=backend,
        wait_s=wait_s,
        gate=gate,
    )

    response = _run_response(
        request,
        snapshot_project_id=snapshot.project_id,
        snapshot_id=snapshot.id,
        run_id=run_row.id,
        run_status=final_status,
        indicator_count=len(ind_args.indicator_slugs),
    )
    if wait_s > 0 and final_status in TERMINAL_RUN_STATUSES:
        response.headers["Preference-Applied"] = f"wait={int(wait_s)}"
    return response


def _run_response(
    request: Request,
    *,
    snapshot_project_id: UUID,
    snapshot_id: UUID,
    run_id: UUID,
    run_status: str,
    indicator_count: int,
) -> Response:
    payload = IndicatorRunResponse(
        project_id=snapshot_project_id,
        snapshot_id=snapshot_id,
        run_id=run_id,
        status=run_status,
        indicator_count=indicator_count,
    )
    return Response(
        content=payload.model_dump_json(),
        status_code=status.HTTP_202_ACCEPTED,
        headers={"Location": f"/api/v1/runs/{run_id}"},
        media_type="application/json",
    )


__all__ = ["router"]
