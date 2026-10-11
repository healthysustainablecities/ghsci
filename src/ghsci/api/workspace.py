"""Artifact-driven project workspace read model.

This projection composes existing authorities. It does not infer availability
from HTTP success, run history, or UI routes, and it never translates a failed
read into an empty artifact collection.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ghsci.api.analysis_state import (
    AnalysisComponentState,
    AnalysisReasonCode,
    AnalysisState,
    AnalysisStateService,
    AnalysisStatus,
)
from ghsci.api.indicator_service import IndicatorListItem, build_indicator_list
from ghsci.api.layers_service import (
    LayerManifestEntry,
    LayersManifestResponse,
    build_layers_manifest,
    tile_coverage_matches,
)
from ghsci.api.map_generation import resolve_current_map_generation
from ghsci.settings import ProjectConfig
from ghsci.spatial.pmtiles import published_archives
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend, ProjectBackend
from ghsci.workflow.registry import PhaseRegistry

ArtifactStatus = Literal["absent", "available", "updating", "stale", "failed"]
WorkspaceAction = Literal[
    "run_workflow",
    "update_workflow",
    "rerun_workflow",
    "view_progress",
    "cancel_workflow",
    "inspect_failure",
    "retry_workflow",
]


class WorkspaceReadiness(BaseModel):
    model_config = ConfigDict(extra="forbid")

    configured: bool
    runnable: bool
    blockers: list[str] = Field(default_factory=list)


class WorkspacePhase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    display_name: str
    available: bool
    unavailable_reason: str | None = None


class WorkspaceIndicatorDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slug: str
    name: str
    description: str | None = None
    category: str | None = None
    result_grain: str
    computation_kind: str
    value_type: str
    unit: str | None = None
    aggregation_method: str | None = None
    result_set_id: UUID
    completed_at: datetime | None = None
    network_mode: str


class WorkspaceReportDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_id: str
    name: str
    language: str
    """BCP 47 tag of the report's language."""
    format: str
    download_url: str
    view_url: str
    """The same PDF, shown in the browser's own viewer rather than saved."""
    completed_at: datetime


class WorkspaceLayerArtifacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ArtifactStatus
    generation: str | None = None
    reason_codes: list[AnalysisReasonCode] = Field(default_factory=list)
    items: list[LayerManifestEntry] = Field(default_factory=list)


class WorkspaceIndicatorArtifacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ArtifactStatus
    reason_codes: list[AnalysisReasonCode] = Field(default_factory=list)
    items: list[WorkspaceIndicatorDescriptor] = Field(default_factory=list)


class WorkspaceReportArtifacts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ArtifactStatus
    items: list[WorkspaceReportDescriptor] = Field(default_factory=list)


class ProjectWorkspaceManifest(BaseModel):
    """The complete, lightweight capability contract for one project workspace."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    project_id: str
    condition: AnalysisStatus
    reason_codes: list[AnalysisReasonCode] = Field(default_factory=list)
    active_workflow_id: str | None = None
    failed_phase_run_id: str | None = None
    readiness: WorkspaceReadiness
    phases: list[WorkspacePhase]
    actions: list[WorkspaceAction]
    prepared_layers: WorkspaceLayerArtifacts
    map_indicators: WorkspaceIndicatorArtifacts
    city_indicators: WorkspaceIndicatorArtifacts
    reports: WorkspaceReportArtifacts


def _artifact_status(component: AnalysisComponentState) -> ArtifactStatus:
    statuses: dict[AnalysisStatus, ArtifactStatus] = {
        "missing": "absent",
        "incomplete": "absent",
        "current": "available",
        "running": "updating",
        "stale": "stale",
        "failed": "failed",
    }
    return statuses[component.status]


def _actions(state: AnalysisState, *, configured: bool) -> list[WorkspaceAction]:
    if not configured:
        return []
    if state.active_run_id is not None or state.overall_status == "running":
        actions: list[WorkspaceAction] = ["view_progress"]
        if state.active_run_id is not None:
            actions.append("cancel_workflow")
        return actions
    if state.overall_status == "failed":
        return ["inspect_failure", "retry_workflow"]
    if state.overall_status == "current":
        return ["rerun_workflow"]
    if state.overall_status in ("stale", "incomplete"):
        return ["update_workflow"]
    return ["run_workflow"]


def _readiness(
    backend: GlobalBackend, project_id: ProjectId, registry: PhaseRegistry
) -> WorkspaceReadiness:
    blockers: list[str] = []
    try:
        draft = backend.project_config.get_draft(project_id)
        if draft is None:
            configured = False
        else:
            ProjectConfig.model_validate(draft)
            configured = True
    except ValidationError:
        configured = False
    if not configured:
        blockers.append("invalid_project_config")
    for phase in registry.phases:
        if phase.key == "report_generation":
            continue
        if not phase.available:
            blockers.append(f"{phase.key}_unavailable")
    return WorkspaceReadiness(
        configured=configured,
        runnable=configured and not blockers,
        blockers=blockers,
    )


def _layers(
    *,
    backend: GlobalBackend,
    control_plane: Any,
    project_id: ProjectId,
    component: AnalysisComponentState,
    project_backend_factory: Callable[[], ProjectBackend] | None,
    artifact_root: Path | None,
) -> WorkspaceLayerArtifacts:
    generation = resolve_current_map_generation(backend, control_plane, project_id)
    # The archives the generation really serves. The cache is keyed by
    # generation, and a baked archive is republished under the SAME generation
    # whenever its results are recomputed: this is what tells the two apart.
    published = (
        published_archives(artifact_root / "tiles" / generation.data_generation)
        if artifact_root is not None and generation is not None
        else None
    )
    manifest: LayersManifestResponse | None = None
    cached = (
        backend.project_layers_manifest.get(project_id)
        if generation is not None
        else None
    )
    if cached is not None and generation is not None:
        try:
            candidate = LayersManifestResponse.model_validate(cached)
            if candidate.version == generation.version and (
                published is None or tile_coverage_matches(cached, published)
            ):
                manifest = candidate
        except ValidationError:
            pass

    if (
        manifest is None
        and generation is not None
        and project_backend_factory is not None
    ):
        manifest = build_layers_manifest(
            project_backend_factory(),
            project_id=project_id,
            generation=generation,
            data_state=component.status,
            tile_revisions=published,
        )
        backend.project_layers_manifest.put(
            project_id=project_id,
            version=generation.version,
            manifest_json=manifest.model_dump(mode="json"),
        )

    status = _artifact_status(component)
    if status == "available" and generation is not None and manifest is None:
        # The serving generation exists but is temporarily unreadable. This is
        # not evidence of absence; keep the tool withheld under an updating state.
        status = "updating"
    return WorkspaceLayerArtifacts(
        status=status,
        generation=generation.version if generation is not None else None,
        reason_codes=component.reason_codes,
        items=manifest.layers if manifest is not None else [],
    )


def _indicator_descriptor(
    item: IndicatorListItem, *, default_network_mode: str
) -> WorkspaceIndicatorDescriptor:
    assert item.result_set_id is not None
    return WorkspaceIndicatorDescriptor(
        slug=item.slug,
        name=item.name,
        description=item.description,
        category=item.category,
        result_grain=item.result_grain,
        computation_kind=item.computation_kind,
        value_type=item.value_type,
        unit=item.unit,
        aggregation_method=item.aggregation_method,
        result_set_id=item.result_set_id,
        completed_at=item.completed_at,
        network_mode=item.network_mode or default_network_mode,
    )


def build_workspace_manifest(
    *,
    backend: GlobalBackend,
    control_plane: Any,
    registry: PhaseRegistry,
    project_id: ProjectId,
    project_backend_factory: Callable[[], ProjectBackend] | None,
    artifact_root: Path | None = None,
) -> ProjectWorkspaceManifest:
    """Compose one workspace response from existing authoritative projections.

    ``artifact_root`` is the project's serving-artifact directory, read only to
    check which tile archives are published; ``None`` skips that check."""
    state = AnalysisStateService(
        backend,
        workflow_outputs=control_plane.phase_output,
        workflow_repository=control_plane.workflow,
        phase_registry=registry,
    ).get_state(project_id)
    readiness = _readiness(backend, project_id, registry)
    indicators = build_indicator_list(
        project_id=project_id,
        repo=backend.project_config,
        control_plane=control_plane,
        project_backend_factory=project_backend_factory,
    )

    # ``computed`` is backed exclusively by the atomically published generation.
    # During replacement it therefore remains one coherent prior snapshot while
    # artifact status communicates ``updating``; failure never masquerades as
    # absence and never exposes the private partial build.
    computed = [item for item in indicators.items if item.computed]
    descriptors = [
        _indicator_descriptor(item, default_network_mode=indicators.network_mode)
        for item in computed
    ]
    map_items = [item for item in descriptors if item.result_grain == "grid_cell"]
    city_items = [item for item in descriptors if item.result_grain == "region"]
    result_status = _artifact_status(state.results)

    def indicator_artifacts(
        items: list[WorkspaceIndicatorDescriptor],
    ) -> WorkspaceIndicatorArtifacts:
        status = result_status
        if status == "available" and not items:
            status = "absent"
        return WorkspaceIndicatorArtifacts(
            status=status,
            reason_codes=state.results.reason_codes,
            items=items,
        )

    return ProjectWorkspaceManifest(
        project_id=str(project_id),
        condition=state.overall_status,
        reason_codes=state.reasons,
        active_workflow_id=state.active_run_id,
        failed_phase_run_id=state.last_failed_phase_run_id,
        readiness=readiness,
        phases=[
            WorkspacePhase(
                key=phase.key,
                display_name=phase.display_name,
                available=phase.available,
                unavailable_reason=phase.unavailable_reason,
            )
            for phase in registry.phases
        ],
        actions=_actions(state, configured=readiness.configured),
        prepared_layers=_layers(
            backend=backend,
            control_plane=control_plane,
            project_id=project_id,
            component=state.map_layers,
            project_backend_factory=project_backend_factory,
            artifact_root=artifact_root,
        ),
        map_indicators=indicator_artifacts(map_items),
        city_indicators=indicator_artifacts(city_items),
        reports=_reports(
            control_plane=control_plane,
            project_id=project_id,
            component=state.reports,
        ),
    )


def _reports(
    *, control_plane: Any, project_id: ProjectId, component: AnalysisComponentState
) -> WorkspaceReportArtifacts:
    """The reports the current report publication rendered, one per language,
    read from its tasks (each names its ``report_run``), so the list needs no
    project database and survives a run holding it.

    They stay listed while out of date or while a run replaces them, as the
    layers do; ``status`` says which."""
    from ghsci.reports.phase import TEMPLATE_NAME

    status = _artifact_status(component)
    current = next(
        (
            state
            for state in control_plane.phase_output.list_current(str(project_id), "")
            if state.phase_key == "report_generation"
        ),
        None,
    )
    output = (
        control_plane.phase_output.get_output(current.current_output_id)
        if current is not None
        else None
    )
    tasks = control_plane.workflow.list_tasks(output.phase_run_id) if output else []

    def url(report_run_id: str) -> str:
        return f"/api/v1/projects/{project_id}/reports/{report_run_id}"

    items = [
        WorkspaceReportDescriptor(
            report_id=task.canonical_output_reference,
            name=TEMPLATE_NAME,
            language=task.node_ref.rsplit(".", 1)[-1],  # report.<template>.<tag>
            format="pdf",
            download_url=url(task.canonical_output_reference),
            view_url=f"{url(task.canonical_output_reference)}?view=true",
            completed_at=task.completed_at,
        )
        for task in sorted(tasks, key=lambda t: t.node_ref)
        if task.status == "succeeded"
        and task.canonical_output_reference is not None
        and task.completed_at is not None
    ]
    if status == "available" and not items:
        status = "absent"
    return WorkspaceReportArtifacts(status=status, items=items)


__all__ = [
    "ArtifactStatus",
    "ProjectWorkspaceManifest",
    "WorkspaceAction",
    "build_workspace_manifest",
]
