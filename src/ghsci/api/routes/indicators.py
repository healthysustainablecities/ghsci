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

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, ConfigDict

from ghsci._hashing import tagged_digest
from ghsci.api.dependencies import ProjectConfigRepoDep, get_db_gate
from ghsci.api.project_db import open_project_backend_or_404, project_db_locked

# Shared run-launch plumbing (deployment-derived paths, worker gate,
# Prefer: wait, dispatch) lives in ghsci.launch.run_launcher so the two run-launching
# routes can never drift and neither imports the other.
from ghsci.indicators import indicator_registry
from ghsci.indicators.planner import catalog_execution_order
from ghsci.settings import StreetNetworkConfig
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.storage.ids import ConfigSnapshotId, ProjectId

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

    from ghsci.domain import NetworkProfile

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
        pid = ProjectId(project_id)
        repo.get_project(pid)  # → 404 not_found if absent

        # "Ingested" = the workflow published a data-preparation output; its
        # pinned snapshot carries the travel mode the results were built under.
        plane = getattr(request.app.state, "control_plane", None)
        built_snapshot_id: str | None = None
        if plane is not None:
            state = plane.phase_output.get_current(str(pid), "", "data_preparation")
            output = (
                plane.phase_output.get_output(state.current_output_id)
                if state is not None
                else None
            )
            phase = (
                plane.workflow.get_phase(output.phase_run_id)
                if output is not None
                else None
            )
            workflow = (
                plane.workflow.get_workflow(phase.workflow_run_id)
                if phase is not None
                else None
            )
            built_snapshot_id = (
                workflow.config_snapshot_id if workflow is not None else None
            )
        ingested = built_snapshot_id is not None
        network_mode: str
        if built_snapshot_id is not None:
            snapshot = repo.get_snapshot(ConfigSnapshotId(UUID(built_snapshot_id)))
            config = project_config_from_stored_json(snapshot.config_json)
            network_mode = config.street_network.profile
        else:
            # No build yet → the mode a fresh apply WOULD use: the saved draft's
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
        if ingested and not project_db_locked(request, project_id):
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
            ingested=ingested,
            network_mode=network_mode,
        )

    return await get_db_gate(request).run(_build, label="indicators:list")


__all__ = ["router"]
