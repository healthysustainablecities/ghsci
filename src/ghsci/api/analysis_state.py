"""Analysis state: project output status derived from settings and publications.

The canonical read model for whether map layers and indicator results match the
current project settings. One authority: the workflow control plane's
publications (``project_phase_state`` + ``phase_outputs``) plus the active
workflow's execution state. The legacy run-ledger read model this replaces
kept a second, parallel answer alive — and the two disagreeing is where an
entire class of "current project shows No results yet" bugs lived.

Technical fingerprints stay internal; API and UI consumers see professional
state/status terms.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from ghsci._hashing import canonical_digest
from ghsci.catalog.resolution import resolve_source_selection
from ghsci.indicators.methodology import DEFAULT_METHODOLOGY
from ghsci.indicators.metrics import indicator_outputs
from ghsci.launch.fingerprints import AnalysisFingerprints
from ghsci.settings import ProjectConfig
from ghsci.settings.accessibility import AccessScoresConfig, OpenSpaceConfig
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.settings.green_space import GreenSpaceConfig
from ghsci.settings.urban_heat import UrbanHeatConfig
from ghsci.storage.errors import (
    DbConnectionClosedError,
    DbLockedError,
    UnresolvableConfigError,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.workflow import (
    IN_FLIGHT_PHASE_STATUSES,
    PhaseOutputRepository,
    WorkflowRepository,
)
from ghsci.storage.project_lease import ProjectDbBusy
from ghsci.workflow.freshness import (
    current_freshness,
    desired_fingerprints,
    fingerprint_for,
)
from ghsci.workflow.publication import current_publication
from ghsci.workflow.registry import PhaseRegistry

if TYPE_CHECKING:
    from ghsci.assets.impact import Affected
    from ghsci.storage.sqlite.backend import SqliteControlPlane

_log = logging.getLogger("ghsci.api.analysis_state")

AnalysisStatus = Literal[
    "missing", "current", "stale", "running", "failed", "incomplete"
]
AnalysisReasonCode = Literal[
    "missing_map_layers",
    "missing_indicator_results",
    "missing_report",
    "settings_changed",
    "region_changed",
    "population_source_changed",
    "indicator_settings_changed",
    "upstream_output_changed",
    "previous_run_failed",
    "code_changed",
]


class AffectedNode(BaseModel):
    """One node a run would touch (``assets.impact``): a loader, an indicator or
    the report. An indicator is the reader's (``metrics.indicator_outputs``), one
    node however many of its outputs are touched. ``will_update``: it is asked for
    something else; ``will_check``: something it reads will update, or other code
    built it, and its own reuse key decides."""

    model_config = ConfigDict(extra="forbid")

    node: str
    kind: Literal["loader", "indicator", "report"]
    status: Literal["will_update", "will_check"]
    reason_codes: list[AnalysisReasonCode]


def _affected_nodes(affected: Sequence[Affected]) -> list[AffectedNode]:
    """A phase's impact as a reader counts it: an indicator updates if any of its
    outputs does, and a working step is no node of its own."""
    from ghsci.assets.graph import indicator_node

    outputs = {
        a.node.removeprefix(indicator_node("")): a
        for a in affected
        if a.kind == "indicator"
    }
    nodes = [
        AffectedNode(
            node=a.node,
            kind=a.kind,
            status=a.status,
            reason_codes=list(a.reason_codes),  # type: ignore[arg-type]
        )
        for a in affected
        if a.kind != "indicator"
    ]
    for key, slugs in indicator_outputs(outputs).items():
        members = [outputs[slug] for slug in slugs]
        nodes.append(
            AffectedNode(
                node=indicator_node(key),
                kind="indicator",
                status=(
                    "will_update"
                    if any(a.status == "will_update" for a in members)
                    else "will_check"
                ),
                reason_codes=list(
                    dict.fromkeys(code for a in members for code in a.reason_codes)  # type: ignore[misc]
                ),
            )
        )
    return nodes


class AnalysisComponentState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: AnalysisStatus
    run_id: str | None = None
    #: When the run behind this verdict finished. The UI needs it to say *when*
    #: what is on screen was produced ("Results computed 27 July") without a
    #: second round-trip. While ``running``, when the results being replaced were
    #: computed; ``None`` when there were none (a first run).
    completed_at: datetime | None = None
    reason_codes: list[AnalysisReasonCode] = []
    #: What a run would do for this component, when it is not current: its
    #: nodes that will update or be checked, in run order. Empty when current.
    affected: list[AffectedNode] = []


def _component(
    status: AnalysisStatus,
    *,
    run_id: str | None = None,
    completed_at: datetime | None = None,
    reason_codes: list[AnalysisReasonCode] | None = None,
) -> AnalysisComponentState:
    return AnalysisComponentState(
        status=status,
        run_id=run_id,
        completed_at=completed_at,
        reason_codes=reason_codes or [],
    )


class AnalysisState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    map_layers: AnalysisComponentState
    indicators: AnalysisComponentState
    #: Whether a consumable indicator-result generation exists. Historical result
    #: sets may remain stored after invalidation, but consumers must not use them.
    results: AnalysisComponentState
    #: The project's reports, the report phase's own verdict. Not part of
    #: ``overall_status``: the map and the results are what the project's state
    #: describes, and a report out of date is updated from the report itself.
    reports: AnalysisComponentState
    overall_status: AnalysisStatus
    reasons: list[AnalysisReasonCode] = []
    active_run_id: str | None = None
    last_failed_phase_run_id: str | None = None
    last_failed_phase: str | None = None


def _model_dict(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True)
    return value


# The implemented phases, as the wire model names them. The read model is
# generic over the registry graph everywhere else; only the wire aliases and
# their "missing" vocabulary are enumerated here, once.
_MAP_PHASE = "data_preparation"
_INDICATOR_PHASE = "indicator_computation"
_REPORT_PHASE = "report_generation"
_MISSING_REASON: dict[str, AnalysisReasonCode] = {
    _MAP_PHASE: "missing_map_layers",
    _INDICATOR_PHASE: "missing_indicator_results",
    _REPORT_PHASE: "missing_report",
}


def _population_fetch_revision(config: ProjectConfig) -> int | None:
    """The revision of the population fetch this project resolves to, when it is not
    the original (see ``_population_fetch.fetch_revision``); ``None`` otherwise, so
    uploads and untouched providers keep the digest they always had."""
    from ghsci.loaders.builtins._population_fetch import fetch_revision

    try:
        params = resolve_source_selection(config.sources.population).params
    except Exception:  # noqa: BLE001 - an unresolvable source has no fetch to version
        return None
    if params.get("source_path"):
        return None  # an upload wins over a preset's fetch spec, which the loader drops
    fetch = params.get("fetch")
    revision = fetch_revision(
        fetch.get("provider") if isinstance(fetch, dict) else None
    )
    return revision if revision > 1 else None


#: Revision of how a grid apportions a boundary cell's population to the analysis
#: region. 2: by the share of its people the source pixels put inside, instead of its
#: area share. Grids whose cells are the source pixels (the canonical grid's 100 m level
#: with GHS-POP, ``raster_pixels``) gave the same numbers both ways and are not flagged.
_POPULATION_APPORTIONING_REVISION = 2


def _population_apportioning_revision(config: ProjectConfig) -> int | None:
    """``_POPULATION_APPORTIONING_REVISION`` for a project whose grid cells aggregate
    several source pixels (a fishnet, a Standard-grid level coarser than 100 m), so its
    regional population and population-weighted results moved; ``None`` otherwise, so
    every other project keeps the digest it had. A WorldPop project on the 100 m level
    moved too, and is flagged by its fetch revision."""
    aggregation = config.aggregation
    coarse = aggregation.method == "metric_regular" or (
        aggregation.method == "canonical"
        and aggregation.active_grid_name != "g1_mollweide_100m"
    )
    return _POPULATION_APPORTIONING_REVISION if coarse else None


def compute_fingerprints(
    config: ProjectConfig, *, population_revisions: bool = True
) -> AnalysisFingerprints:
    """The digests the freshness oracle compares: each phase's over what its own
    nodes are asked to build, their settings identities, and nothing else.

    - Data preparation: each loader's params (``loader_settings_identities``),
      the same projection its reuse key takes, with the source's name kept since
      no bytes are read yet; plus the methodology when it is not the default (a
      switch re-runs every phase, by decision) and the population revisions.
    - Indicators: each computed indicator's ``effective_params_json`` and the
      travel mode.
    - Report: the settings the report itself reads (its text, the datasets it
      cites, how the analysis it describes was set up).

    A phase reads the phases before it through their outputs, not their
    settings: a change upstream reaches it as ``blocked`` and then
    ``upstream_generation_changed``, so hashing upstream settings again only made
    a setting that feeds none of a phase's nodes (a citation, the map's
    population threshold) mark it out of date. Code is left out on purpose: a
    deploy is not a settings change, and the runtime keys already notice it.

    ``population_revisions=False`` leaves out the population revisions (the
    fetch's and the grid's apportioning), to tell "only how the population is
    produced moved" from "a setting changed"."""
    from ghsci.indicators.config import indicator_settings_identities
    from ghsci.orchestration.resolver.apply_resolution import (
        loader_settings_identities,
    )

    def identities(of: Any) -> Any:
        # A config no run could resolve has no node identities. The whole of it
        # stands in, so it never reads as current; the run says what is wrong.
        try:
            return of(config)
        except UnresolvableConfigError:
            return {"unresolvable": _model_dict(config)}

    map_payload: dict[str, Any] = {"loaders": identities(loader_settings_identities)}
    if config.methodology != DEFAULT_METHODOLOGY:
        map_payload["methodology"] = config.methodology
    if population_revisions:
        if revision := _population_fetch_revision(config):
            map_payload["population_fetch_revision"] = revision
        if apportioning := _population_apportioning_revision(config):
            map_payload["population_apportioning_revision"] = apportioning
    indicator_payload = {
        "network_mode": config.street_network.profile,
        "indicators": identities(indicator_settings_identities),
    }
    from ghsci.reports.build import report_settings_identity

    report_payload = report_settings_identity(config)
    return AnalysisFingerprints(
        map_layers=canonical_digest(map_payload),
        indicators=canonical_digest(indicator_payload),
        reports=canonical_digest(report_payload),
    )


def legacy_fingerprints(
    config: ProjectConfig, *, population_revisions: bool = True
) -> AnalysisFingerprints:
    """The digests :func:`compute_fingerprints` replaced: hand-picked config
    sections, each phase's including every section of the phases before it.
    Frozen, for one reason: re-stamping a publication built under them
    (``api.fingerprint_backfill``), only where they still reproduce the
    digest it stored. Never compare a draft against them."""
    map_payload = {
        "region": _model_dict(config.region),
        "metric_crs": _model_dict(config.metric_crs),
        "default_source_crs": _model_dict(config.default_source_crs),
        "target_year": config.target_year,
        "country": _model_dict(config.country),
        "sources": _model_dict(config.sources),
        # The lattice (`aggregation`) and the value knobs (`population`,
        # minus `threshold`) both feed `apply_resolution.raster_grid_params`
        # — omitting either would let a lattice or rounding switch leave the
        # digest byte-identical while the map reports "current" against the
        # previous grid.
        #
        # `threshold` is excluded, matching the exclude= in
        # `apply_resolution.raster_grid_params` exactly: it is a client-side
        # map filter on `population_total`, never threaded to the loader, so
        # the grid is built complete either way. Hashing it would make a
        # display toggle invalidate the build and force a full re-apply.
        # The rule for this payload is what ingestion consumes, not what the
        # section happens to contain.
        "aggregation": _model_dict(config.aggregation),
        "population": config.population.model_dump(
            mode="json", by_alias=True, exclude={"threshold"}
        ),
        "street_network": _model_dict(config.street_network),
        "sample_points": _model_dict(config.sample_points),
        "poi": _model_dict(config.poi),
    }
    # Everything below changes what a run produces, and was missing: switching
    # the science version or the open-space filter left both phases "current".
    # Added only when not the default, so every existing project (all default)
    # keeps the digest it has and is not flagged out of date by this change.
    if config.methodology != DEFAULT_METHODOLOGY:
        map_payload["methodology"] = config.methodology
    if config.open_space != OpenSpaceConfig():
        map_payload["open_space"] = _model_dict(config.open_space)
    if config.green_space != GreenSpaceConfig():
        map_payload["green_space"] = _model_dict(config.green_space)
    if config.custom_areas is not None:
        map_payload["custom_areas"] = _model_dict(config.custom_areas)
    if config.urban_heat != UrbanHeatConfig():
        map_payload["urban_heat"] = _model_dict(config.urban_heat)
    if population_revisions:
        if revision := _population_fetch_revision(config):
            map_payload["population_fetch_revision"] = revision
        if apportioning := _population_apportioning_revision(config):
            map_payload["population_apportioning_revision"] = apportioning
    indicator_payload: dict[str, Any] = {
        "map_layers": map_payload,
        "indicators": _model_dict(config.indicators),
    }
    if config.access_scores != AccessScoresConfig():
        indicator_payload["access_scores"] = _model_dict(config.access_scores)
    # The report reads the indicators' results and settings no analysis
    # reads (the narrative, photographs, boundary layers, the name and the
    # authors): editing those makes only the report out of date. `version`
    # re-renders every project's report when the report itself changes.
    report_payload = {
        "indicators": indicator_payload,
        "reporting": _model_dict(config.reporting),
        "name": config.name,
        "authors": list(config.documentation.authors),
        "version": 1,
    }
    return AnalysisFingerprints(
        map_layers=canonical_digest(map_payload),
        indicators=canonical_digest(indicator_payload),
        reports=canonical_digest(report_payload),
    )


class AnalysisStateService:
    """Computes analysis state from the draft plus workflow publications."""

    def __init__(
        self,
        backend: GlobalBackend,
        control_plane: SqliteControlPlane,
        phase_registry: PhaseRegistry | None = None,
    ) -> None:
        self._backend = backend
        self._control_plane = control_plane
        self._phase_registry = phase_registry

    #: Kept as a method for callers holding a service; it reads only the config.
    compute_fingerprints = staticmethod(compute_fingerprints)

    def get_state(self, project_id: ProjectId) -> AnalysisState:
        self._plane()
        # 404 boundary: an unknown project is not "no analysis yet".
        self._control_plane.project_config.get_project(project_id)
        draft = self._control_plane.project_config.get_draft(project_id)
        return self._state_for(project_id, draft, check_results=True)

    def overall_statuses(
        self, drafts: Mapping[ProjectId, Mapping[str, object] | None]
    ) -> dict[ProjectId, AnalysisStatus]:
        """``overall_status`` of many projects, from their drafts: the project list.

        The same decision as ``get_state`` except that what a run would redo
        is not worked out and stored results are not looked up. Both need each
        project's own database, and a list must not open one per row, so
        ``results`` follows the indicator verdict. The two answers differ only where storage disagrees
        with the publications: result sets deleted while the indicator phase
        stays current (both ways of deleting them invalidate it: project reset,
        ``DELETE …/indicator-results``), or result sets stored with no indicator
        publication at all (a control plane rebuilt under existing project
        databases), which ``get_state`` calls stale and the list missing."""
        self._plane()
        # ponytail: ~7 indexed control-plane reads per project; read the plane in
        # bulk by project id if lists reach hundreds.
        return {
            project_id: self._state_for(
                project_id, draft, check_results=False
            ).overall_status
            for project_id, draft in drafts.items()
        }

    def last_run_times(self) -> dict[str, datetime]:
        """When each project's latest workflow finished, keyed by project id."""
        return self._plane()[1].last_completed_at_by_project("")

    def _plane(self) -> tuple[PhaseOutputRepository, WorkflowRepository, PhaseRegistry]:
        cp = self._control_plane
        registry = self._phase_registry
        if registry is None:
            raise RuntimeError(
                "AnalysisStateService needs the phase registry; construct it "
                "with phase_registry"
            )
        return cp.phase_output, cp.workflow, registry

    def _state_for(
        self,
        project_id: ProjectId,
        draft: Mapping[str, object] | None,
        *,
        check_results: bool,
    ) -> AnalysisState:
        outputs, workflows, registry = self._plane()
        project_key = str(project_id)
        active = workflows.find_active_workflow(project_key, "")
        latest = active or workflows.get_latest_workflow(project_key, "")

        config: ProjectConfig | None
        try:
            config = ProjectConfig.model_validate(draft) if draft is not None else None
        except ValidationError:
            config = None
        if config is None:
            # A partial draft is first-class; freshness is unanswerable against
            # an incomplete intent, not an error.
            incomplete = _component("incomplete")
            return AnalysisState(
                project_id=project_key,
                map_layers=incomplete,
                indicators=incomplete,
                results=incomplete,
                reports=incomplete,
                overall_status="incomplete",
                reasons=["settings_changed"],
                active_run_id=active.id if active is not None else None,
            )

        desired = compute_fingerprints(config)
        # Only worked out when a verdict needs it: what the digests would be had the
        # fetch's revision not moved (see ``published_component``).
        revision_free: list[AnalysisFingerprints] = []

        freshness = current_freshness(
            registry=registry,
            outputs=outputs,
            project_id=project_key,
            scenario_key="",
            desired=desired,
            lifecycle=self._backend.project_lifecycle,
        )
        stored = {
            state.phase_key: state for state in outputs.list_current(project_key, "")
        }

        def published_component(phase_key: str) -> AnalysisComponentState:
            """One phase's verdict, read from the freshness oracle directly.

            The oracle already distinguishes current/stale/blocked/missing;
            re-deriving any of that from raw pointers here is how the previous
            model silently collapsed ``blocked``.
            """
            state = stored.get(phase_key)
            output = (
                outputs.get_output(state.current_output_id)
                if state is not None
                else None
            )
            run_id = output.phase_run_id if output is not None else None
            completed_at = output.created_at if output is not None else None
            verdict = freshness.get(phase_key, "missing")
            missing_reason = _MISSING_REASON.get(phase_key, "settings_changed")
            if verdict == "current":
                return _component("current", run_id=run_id, completed_at=completed_at)
            if verdict in ("missing", "unavailable") or state is None:
                return _component("missing", reason_codes=[missing_reason])
            # stale: this phase's own inputs changed or its current output was
            # explicitly invalidated by an upstream publication. blocked: a
            # prerequisite is not current. Keep these reasons distinct so every
            # consumer can explain the same validity decision without heuristics.
            reasons: list[AnalysisReasonCode]
            if (
                verdict == "blocked"
                or state.invalidation_reason == "upstream_generation_changed"
            ):
                reasons = ["upstream_output_changed"]
            elif state.invalidation_reason == "partial_apply":
                # A run on other settings stopped part-way and rewrote part of the
                # store. If the draft was reverted since, "settings changed" would be
                # untrue; if it moved on again, it is true as well.
                reasons = ["previous_run_failed"]
                if state.input_fingerprint != fingerprint_for(desired, phase_key):
                    reasons.append("settings_changed")
            elif state.input_fingerprint == fingerprint_for(desired, phase_key):
                # Built from these very settings. A run that was to replace what is
                # upstream marked it out of date and is still going, or stopped before
                # it did; with any other cause, what it wrote is gone.
                if not (state.invalidation_reason or "").startswith("upstream_"):
                    reasons = [missing_reason]
                elif active is not None:
                    reasons = ["upstream_output_changed"]
                else:
                    reasons = ["previous_run_failed"]
            else:
                reasons = ["settings_changed"]
                if not revision_free:
                    revision_free.append(
                        compute_fingerprints(config, population_revisions=False)
                    )
                if state.input_fingerprint == fingerprint_for(
                    revision_free[0], phase_key
                ):
                    # Nothing was changed by anyone: the population fetch now returns
                    # different data, or the grid now apportions it differently (a
                    # revision), so the output was built from population that no longer
                    # is what the settings resolve to.
                    reasons = ["population_source_changed"]
            if phase_key == _INDICATOR_PHASE and state.invalidation_reason in (
                "results_deleted",
                "project_reset",
            ):
                completed_at = None  # What that run made is gone.
            return _component(
                "stale",
                run_id=run_id,
                completed_at=completed_at,
                reason_codes=reasons,
            )

        map_state = published_component(_MAP_PHASE)
        indicator_state = published_component(_INDICATOR_PHASE)
        report_state = published_component(_REPORT_PHASE)

        # --- Execution overlay: what is happening right now ------------
        active_id: str | None = None
        if active is not None:
            active_id = active.id
            phases = workflows.list_phases(active.id)
            executing = next(
                (phase for phase in phases if phase.status in IN_FLIGHT_PHASE_STATUSES),
                None,
            )
            status_of = {phase.phase_key: phase.status for phase in phases}
            # This run will replace the indicators: its data preparation has
            # started and its indicator phase is still to come. The previous
            # results must not read as current or merely stale meanwhile. The
            # project database is readable again before the indicator phase is
            # readied (1-6 s measured locally), and a map that paints stale
            # results showed the old choropleth there, between a blank one and
            # the new one.
            replacing_indicators = status_of.get(_INDICATOR_PHASE) in (
                "pending",
                "blocked",
            ) and status_of.get(_MAP_PHASE) in ("running", "cancelling", "succeeded")
            if executing is not None and executing.phase_key == _MAP_PHASE:
                map_state = _component("running")
                if indicator_state.status == "current":
                    # A rebuild in progress supersedes downstream currency.
                    indicator_state = indicator_state.model_copy(
                        update={"status": "stale"}
                    )
            if replacing_indicators or (
                executing is not None and executing.phase_key == _INDICATOR_PHASE
            ):
                # When the results it replaces were computed: none, on a first run.
                indicator_state = _component(
                    "running", completed_at=indicator_state.completed_at
                )
            elif executing is not None and executing.phase_key == _REPORT_PHASE:
                report_state = _component("running")
            if (
                replacing_indicators
                or (
                    executing is not None
                    and executing.phase_key in (_MAP_PHASE, _INDICATOR_PHASE)
                )
            ) and report_state.status == "current":
                report_state = report_state.model_copy(update={"status": "stale"})
        last_failed_phase_run_id: str | None = None
        last_failed_phase: str | None = None
        if (
            active is None
            and latest is not None
            and latest.status in ("failed", "cancelled")
        ):
            # Attach the failure to the phase that carries it — a phase that
            # failed/was cancelled, or one whose *publication* failed (a
            # workflow can fail with every phase succeeded; that failure must
            # not be invisible). Only when the failure is still about the
            # user's current intent (fingerprints match).
            wanted = desired_fingerprints(registry=registry, desired=desired)
            phases = workflows.list_phases(latest.id)
            culprit = next(
                (
                    phase
                    for phase in reversed(phases)
                    if phase.status in ("failed", "cancelled")
                    or phase.publication_status == "failed"
                ),
                None,
            )
            if culprit is not None and culprit.desired_input_fingerprint == wanted.get(
                culprit.phase_key
            ):
                last_failed_phase_run_id = culprit.id
                last_failed_phase = culprit.phase_key
                failed = AnalysisComponentState(
                    status="failed",
                    run_id=culprit.id,
                    completed_at=culprit.completed_at,
                    reason_codes=["previous_run_failed"],
                )
                if culprit.phase_key == _MAP_PHASE:
                    # A same-input rerun retains and restores the last serving
                    # generation. Keep that output usable while reporting the
                    # failed attempt separately at the top level.
                    if map_state.status != "current":
                        map_state = failed
                elif culprit.phase_key == _INDICATOR_PHASE:
                    if indicator_state.status != "current":
                        indicator_state = failed
                elif culprit.phase_key == _REPORT_PHASE:
                    if report_state.status != "current":
                        report_state = failed

        if check_results:
            # Not for the project list: it shows only the verdict, and this
            # opens the project's database and hashes the deployed code.
            map_state, indicator_state, report_state = self._with_affected(
                project_id, config, map_state, indicator_state, report_state
            )

        # --- Results: what the view can paint RIGHT NOW ----------------
        # Presence is checked against the BUILT configuration's travel mode,
        # not the draft's: switching walking→cycling must read as "out of
        # date", never as "my results disappeared".
        results_state = (
            self._results_state(project_id, project_key, indicator_state, config)
            if check_results
            else indicator_state
        )

        reasons = list(
            dict.fromkeys(
                map_state.reason_codes
                + indicator_state.reason_codes
                + results_state.reason_codes
                + (
                    ["previous_run_failed"]
                    if last_failed_phase_run_id is not None
                    else []
                )
            )
        )
        return AnalysisState(
            project_id=project_key,
            map_layers=map_state,
            indicators=indicator_state,
            results=results_state,
            reports=report_state,
            overall_status=(
                "running"
                if active is not None
                else (
                    "failed"
                    if last_failed_phase_run_id is not None
                    else self._overall(
                        map_state.status, indicator_state.status, results_state.status
                    )
                )
            ),
            reasons=reasons,
            active_run_id=active_id,
            last_failed_phase_run_id=last_failed_phase_run_id,
            last_failed_phase=last_failed_phase,
        )

    # --- Internals ----------------------------------------------------

    def _results_state(
        self,
        project_id: ProjectId,
        project_key: str,
        indicator_state: AnalysisComponentState,
        draft_config: ProjectConfig,
    ) -> AnalysisComponentState:
        if indicator_state.status == "running":
            return indicator_state
        built = self._built_config(project_key) or draft_config
        stored = self._has_results(project_id, built)
        if stored is None:
            # Unreadable, not empty: the project database is owned by an apply
            # worker. Report what the indicator component knows rather than
            # asserting an absence we could not verify — the next poll, once the
            # worker lets go, answers properly.
            return indicator_state
        if not stored:
            return _component("missing", reason_codes=["missing_indicator_results"])
        if indicator_state.status == "current":
            return indicator_state
        # Stored but invalid for the current dependency/configuration generation.
        # Storage retention is not permission to expose it to consumers.
        return _component(
            "stale",
            run_id=indicator_state.run_id,
            completed_at=indicator_state.completed_at,
            reason_codes=indicator_state.reason_codes or ["settings_changed"],
        )

    def _with_affected(
        self,
        project_id: ProjectId,
        config: ProjectConfig,
        *components: AnalysisComponentState,
    ) -> tuple[AnalysisComponentState, ...]:
        """The components, each not current one with what a run would do for it
        (``assets.impact``). A read model: a failure here leaves the list empty
        and changes no verdict."""
        from ghsci.assets.impact import Built, impact
        from ghsci.code_version import code_version

        phases = (_MAP_PHASE, _INDICATOR_PHASE, _REPORT_PHASE)
        if all(c.status in ("current", "running", "incomplete") for c in components):
            return components
        try:
            by_phase = impact(
                config,
                {
                    phase: Built(
                        *self._built(str(project_id), phase, project_id=project_id)
                    )
                    for phase in phases
                },
                code_version=code_version(),
            )
        except Exception:  # noqa: BLE001 - the preview never fails the state
            _log.warning("impact preview failed for %s", project_id, exc_info=True)
            return components
        return tuple(
            component
            if component.status in ("current", "running", "incomplete")
            else component.model_copy(
                update={"affected": _affected_nodes(by_phase[phase])}
            )
            for component, phase in zip(components, phases, strict=True)
        )

    def _built(
        self, project_key: str, phase_key: str, *, project_id: ProjectId | None = None
    ) -> tuple[ProjectConfig | None, str | None, frozenset[str] | None]:
        """The settings, the deployed commit and (given ``project_id``) the nodes'
        own code identities a phase's current output was built with; ``(None, None,
        None)`` when it has none or its snapshot cannot be read."""
        outputs, workflows, _ = self._plane()
        published = current_publication(outputs, workflows, project_key, phase_key)
        if published is None or published.workflow.config_snapshot_id is None:
            return None, None, None
        try:
            snapshot = self._control_plane.project_config.get_snapshot(
                ConfigSnapshotId(UUID(published.workflow.config_snapshot_id))
            )
            config = project_config_from_stored_json(snapshot.config_json)
        except Exception:  # noqa: BLE001 - an unreadable snapshot has no build to compare
            return None, None, None
        return (
            config,
            published.workflow.code_version,
            self._recorded_codes(project_id, phase_key, published.phase.id, config)
            if project_id is not None
            else None,
        )

    def _recorded_codes(
        self,
        project_id: ProjectId,
        phase_key: str,
        phase_run_id: str,
        config: ProjectConfig,
    ) -> frozenset[str] | None:
        """The code identities a phase's current output recorded: each loader's in
        its ingestion run, each indicator's in its result set. ``None`` when it
        recorded none (built before they were) or the project database cannot
        be read; the preview then compares the deployed commit."""
        try:
            project = self._backend.open_project_backend(project_id)
            if phase_key == _MAP_PHASE:
                recorded = {
                    run.details_json.get("loader_code_version")
                    for run in project.ingestion_run.list_by_phase_run(
                        RunId(UUID(phase_run_id))
                    )
                }
            elif phase_key == _INDICATOR_PHASE:
                recorded = {
                    rs.lineage_json.get("code")
                    for rs in project.indicator_result.current_succeeded_sets_by_slug(
                        network_mode=config.street_network.profile, scenario_id=None
                    ).values()
                }
            else:
                return None
        except Exception:  # noqa: BLE001 - a read model never fails the state
            return None
        return frozenset(c for c in recorded if isinstance(c, str)) or None

    def _built_config(self, project_key: str) -> ProjectConfig | None:
        """The configuration the current indicator results were produced under.

        Resolved through the publication chain: current indicator output → its
        phase → its workflow → the pinned snapshot. Falls back through the
        data-preparation output, then (at the caller) the draft.
        """
        return next(
            (
                c
                for p in (_INDICATOR_PHASE, _MAP_PHASE)
                if (c := self._built(project_key, p)[0]) is not None
            ),
            None,
        )

    def _has_results(self, project_id: ProjectId, config: ProjectConfig) -> bool | None:
        """Whether any indicator result can be read for ``config``.

        Three answers, not two: ``None`` means the question could not be asked
        because another process owns the database. That is a different fact from
        "no results", and conflating them is what made the analysis panel flicker
        through `missing` for the length of every data preparation.

        Storage presence, not run history: Maintenance "Delete indicator
        results" leaves history behind after wiping the sets, and promising a
        view that cannot render is the failure the results component exists to
        prevent.
        """
        try:
            project_backend = self._backend.open_project_backend(project_id)
            sets = project_backend.indicator_result.current_succeeded_sets_by_slug(
                network_mode=config.street_network.profile,
                scenario_id=None,
            )
            return bool(project_backend.grid_layers.readable(sets.values()))
        except (DbLockedError, DbConnectionClosedError, ProjectDbBusy):
            # Somebody else owns the project database — an apply worker, almost
            # always. We did not learn that there are no results; we learned we
            # cannot look. Saying "missing" here would blank the results panel for
            # the length of a data preparation and then repopulate it, which reads
            # as data loss. `None` means unknown, and the caller keeps whatever it
            # last knew.
            return None
        except Exception:
            # A read model must never raise — it powers a GET. Any other failure
            # (an absent database, a corrupt row) genuinely means nothing is
            # paintable.
            return False

    @staticmethod
    def _overall(*component_statuses: AnalysisStatus) -> AnalysisStatus:
        order: tuple[AnalysisStatus, ...] = (
            "running",
            "failed",
            "incomplete",
            "stale",
            "missing",
        )
        for status in order:
            if status in component_statuses:
                return status
        return "current"


__all__ = [
    "AnalysisComponentState",
    "AnalysisFingerprints",
    "AnalysisReasonCode",
    "AnalysisState",
    "AnalysisStateService",
    "AnalysisStatus",
]
