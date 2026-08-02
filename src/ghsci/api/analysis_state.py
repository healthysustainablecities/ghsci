"""Analysis state: project output status derived from settings and runs.

This module is the canonical read model for whether map layers and indicator
results match the current project settings. It deliberately keeps technical
fingerprints internal; API and UI consumers see professional state/status terms.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from ghsci.settings import ProjectConfig
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.backend import GlobalBackend
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRepository,
    WorkflowRepository,
)
from ghsci.workflow.registry import PhaseRegistry

AnalysisStatus = Literal[
    "missing", "current", "stale", "running", "failed", "incomplete"
]
AnalysisScope = Literal["map_layers", "indicators", "display_only"]
AnalysisReasonCode = Literal[
    "missing_map_layers",
    "missing_indicator_results",
    "settings_changed",
    "region_changed",
    "population_source_changed",
    "indicator_settings_changed",
    "previous_run_failed",
]


class AnalysisComponentState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: AnalysisStatus
    run_id: str | None = None
    #: When the run behind this verdict finished. The UI needs it to say *when*
    #: what is on screen was produced ("Results computed 27 July") without a
    #: second round-trip to the runs endpoint.
    completed_at: datetime | None = None
    reason_codes: list[AnalysisReasonCode] = []


def _component(
    status: AnalysisStatus,
    row: Any | None = None,
    reason_codes: list[AnalysisReasonCode] | None = None,
) -> AnalysisComponentState:
    """A component verdict, with identity + timing taken from the run behind it."""
    return AnalysisComponentState(
        status=status,
        run_id=str(row.id) if row is not None else None,
        completed_at=getattr(row, "completed_at", None) if row is not None else None,
        reason_codes=reason_codes or [],
    )


class AnalysisState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    map_layers: AnalysisComponentState
    indicators: AnalysisComponentState
    #: What is VIEWABLE right now, which is not the same question as
    #: ``indicators`` ("is a compute needed?"). A settings edit makes indicators
    #: non-current immediately, while the previous run's results are still stored
    #: and still worth showing — marked out of date, not hidden.
    results: AnalysisComponentState
    overall_status: AnalysisStatus
    reasons: list[AnalysisReasonCode] = []
    active_run_id: str | None = None


class AnalysisFingerprints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    map_layers: str
    indicators: str


# Both ingest kinds count as "what built the map" — the in-flight branch already
# treats them as one, so excluding `partial_data_preparation` here made a succeeded partial
# re-ingest invisible to `latest_current_ingestion`.
_INGEST_RUN_KINDS = {"data_preparation", "partial_data_preparation"}
_INDICATOR_RUN_KINDS = {"indicator_computation"}


def _stable_digest(payload: Any) -> str:
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _model_dict(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", by_alias=True)
    return value


class AnalysisStateService:
    """Computes analysis state from the current draft plus durable run history."""

    def __init__(
        self,
        backend: GlobalBackend,
        *,
        workflow_outputs: PhaseOutputRepository | None = None,
        workflow_repository: WorkflowRepository | None = None,
        phase_registry: PhaseRegistry | None = None,
    ) -> None:
        self._backend = backend
        self._workflow_outputs = workflow_outputs
        self._workflow_repository = workflow_repository
        self._phase_registry = phase_registry

    def compute_fingerprints(self, config: ProjectConfig) -> AnalysisFingerprints:
        map_payload = {
            "region": _model_dict(config.region),
            "metric_crs": _model_dict(config.metric_crs),
            "default_source_crs": _model_dict(config.default_source_crs),
            "target_year": config.target_year,
            "country": _model_dict(config.country),
            "sources": _model_dict(config.sources),
            # Grid-processing knobs, not source identity — `sources.population`
            # carries the dataset, `population` carries how its pixels become
            # cells. Omitting this section let a lattice switch leave the digest
            # byte-identical, and the map kept reporting "current" while built
            # on the previous grid.
            #
            # `threshold` is excluded, matching the exclude= in
            # `apply_resolution.raster_grid_params` exactly: it is a client-side
            # map filter on `population_total`, never threaded to the loader, so
            # the grid is built complete either way. Hashing it would make a
            # display toggle invalidate the build and force a full re-apply.
            # The rule for this payload is what ingestion consumes, not what the
            # section happens to contain.
            "population": config.population.model_dump(
                mode="json", by_alias=True, exclude={"threshold"}
            ),
            "street_network": _model_dict(config.street_network),
            "sample_points": _model_dict(config.sample_points),
            "poi": _model_dict(config.poi),
        }
        indicator_payload = {
            "map_layers": map_payload,
            "indicators": _model_dict(config.indicators),
        }
        return AnalysisFingerprints(
            map_layers=_stable_digest(map_payload),
            indicators=_stable_digest(indicator_payload),
        )

    def get_state(self, project_id: ProjectId) -> AnalysisState:
        legacy = self._get_legacy_state(project_id)
        if (
            self._workflow_outputs is None
            or self._workflow_repository is None
            or self._phase_registry is None
            or legacy.overall_status == "incomplete"
        ):
            return legacy
        return self._overlay_workflow_state(project_id, legacy)

    def _get_legacy_state(self, project_id: ProjectId) -> AnalysisState:
        self._backend.project_config.get_project(project_id)
        in_flight = self._backend.run.find_in_flight(project_id, scenario_id=None)
        draft = self._backend.project_config.get_draft(project_id)
        built_run = self.latest_current_ingestion(project_id, fingerprint=None)
        built_fingerprint = self._run_fingerprint(built_run, "map_layers")

        try:
            config = ProjectConfig.model_validate(draft) if draft is not None else None
        except ValidationError:
            return AnalysisState(
                project_id=str(project_id),
                map_layers=_component("incomplete"),
                indicators=_component("incomplete"),
                results=_component("incomplete"),
                overall_status="incomplete",
                reasons=["settings_changed"],
                active_run_id=str(in_flight.id) if in_flight is not None else None,
            )

        if config is None:
            current = None
        else:
            current = self.compute_fingerprints(config)

        if in_flight is not None:
            # An ingest (apply) run is (re)building the map → map layers running.
            if in_flight.kind in ("data_preparation", "partial_data_preparation"):
                running = _component("running", in_flight)
                return AnalysisState(
                    project_id=str(project_id),
                    map_layers=running,
                    indicators=_component("stale"),
                    # A rebuild does not delete the previous run's results, so the
                    # view keeps whatever it had until the new ones land.
                    results=self._results_state(project_id, built_run, "stale"),
                    overall_status="running",
                    reasons=[],
                    active_run_id=str(in_flight.id),
                )
            # An indicator_computation compute reads the existing (committed) map layers
            # in-process — the map stays current; only indicators/results run.
            running_indicators = _component("running", in_flight)
            map_state = self._map_state(
                project_id, current, built_run, built_fingerprint
            )
            return AnalysisState(
                project_id=str(project_id),
                map_layers=map_state,
                indicators=running_indicators,
                results=running_indicators,
                overall_status="running",
                reasons=[],
                active_run_id=str(in_flight.id),
            )

        map_state = self._map_state(project_id, current, built_run, built_fingerprint)
        indicator_state = self._indicator_state(project_id, current, built_run)
        reasons = list(
            dict.fromkeys(map_state.reason_codes + indicator_state.reason_codes)
        )
        # Results carry the same reasons so the "out of date" banner can name what
        # changed (region, population source, …) without a second lookup.
        results_state = self._results_state(
            project_id, built_run, indicator_state.status, reasons
        )
        overall = self._overall(map_state.status, indicator_state.status)
        return AnalysisState(
            project_id=str(project_id),
            map_layers=map_state,
            indicators=indicator_state,
            results=results_state,
            overall_status=overall,
            reasons=reasons,
            active_run_id=None,
        )

    def _overlay_workflow_state(
        self, project_id: ProjectId, legacy: AnalysisState
    ) -> AnalysisState:
        """Make workflow publications the freshness authority.

        The legacy run ledger remains a compatibility source while old routes
        exist, but workflow phases intentionally do not open duplicate legacy
        runs. Without this overlay the workflow could publish successfully and
        the Analysis page would still report its outputs missing forever.
        """

        from ghsci.workflow.freshness import phase_states
        from ghsci.workflow.scope import derive_freshness

        outputs = self._workflow_outputs
        workflows = self._workflow_repository
        registry = self._phase_registry
        assert outputs is not None and workflows is not None and registry is not None
        draft = self._backend.project_config.get_draft(project_id)
        try:
            config = ProjectConfig.model_validate(draft)
        except ValidationError:
            return legacy
        desired = self.compute_fingerprints(config)
        project_key = str(project_id)
        active = workflows.find_active_workflow(project_key, "")
        latest = active or workflows.get_latest_workflow(project_key, "")
        stored_states = outputs.list_current(project_key, "")
        # Existing installations can have valid legacy outputs but no workflow
        # projection yet. Preserve that read model until the first workflow is
        # started/published; a clean-start deployment never takes this branch.
        if (
            not stored_states
            and active is None
            and (latest is None or latest.status == "succeeded")
        ):
            return legacy
        freshness = derive_freshness(
            registry,
            phase_states(
                registry=registry,
                outputs=outputs,
                project_id=project_key,
                scenario_key="",
                desired=desired,
            ),
        )

        def published_component(
            phase_key: str, missing_reason: AnalysisReasonCode
        ) -> AnalysisComponentState:
            current = outputs.get_current(project_key, "", phase_key)
            output = (
                outputs.get_output(current.current_output_id)
                if current is not None
                else None
            )
            verdict = freshness.get(phase_key, "missing")
            status_value: AnalysisStatus
            if verdict == "current":
                status_value = "current"
            elif current is None:
                status_value = "missing"
            else:
                status_value = "stale"
            return AnalysisComponentState(
                status=status_value,
                run_id=output.phase_run_id if output is not None else None,
                completed_at=output.created_at if output is not None else None,
                reason_codes=(
                    []
                    if status_value == "current"
                    else [missing_reason]
                    if current is None
                    else ["settings_changed"]
                ),
            )

        map_state = published_component("data_preparation", "missing_map_layers")
        indicator_state = published_component(
            "indicator_computation", "missing_indicator_results"
        )
        active_id: str | None = None
        if active is not None:
            active_id = active.id
            executing = next(
                (
                    phase
                    for phase in workflows.list_phases(active.id)
                    if phase.status in ("ready", "running", "cancelling")
                ),
                None,
            )
            if executing is not None and executing.phase_key == "data_preparation":
                map_state = _component("running")
                indicator_state = indicator_state.model_copy(
                    update={"status": "stale" if indicator_state.run_id else "missing"}
                )
            elif (
                executing is not None and executing.phase_key == "indicator_computation"
            ):
                indicator_state = _component("running")
        elif latest is not None and latest.status in ("failed", "cancelled"):
            failed_phase = next(
                (
                    phase
                    for phase in reversed(workflows.list_phases(latest.id))
                    if phase.status in ("failed", "cancelled")
                ),
                None,
            )
            wanted = {
                "data_preparation": desired.map_layers,
                "indicator_computation": desired.indicators,
            }
            if (
                failed_phase is not None
                and failed_phase.desired_input_fingerprint
                == wanted.get(failed_phase.phase_key)
            ):
                failed = AnalysisComponentState(
                    status="failed",
                    run_id=failed_phase.id,
                    completed_at=failed_phase.completed_at,
                    reason_codes=["previous_run_failed"],
                )
                if failed_phase.phase_key == "data_preparation":
                    map_state = failed
                elif failed_phase.phase_key == "indicator_computation":
                    indicator_state = failed

        has_results = self._has_results_for_config(project_id, config)
        if not has_results:
            results_state = _component(
                "missing", reason_codes=["missing_indicator_results"]
            )
        elif indicator_state.status == "current":
            results_state = indicator_state
        elif indicator_state.status == "running":
            results_state = indicator_state
        else:
            results_state = indicator_state.model_copy(update={"status": "stale"})

        reasons = list(
            dict.fromkeys(map_state.reason_codes + indicator_state.reason_codes)
        )
        return AnalysisState(
            project_id=project_key,
            map_layers=map_state,
            indicators=indicator_state,
            results=results_state,
            overall_status=(
                "running"
                if active is not None
                else self._overall(map_state.status, indicator_state.status)
            ),
            reasons=reasons,
            active_run_id=active_id,
        )

    def _has_results_for_config(
        self, project_id: ProjectId, config: ProjectConfig
    ) -> bool:
        try:
            project_backend = self._backend.open_project_backend(project_id)
            return bool(
                project_backend.indicator_result.current_succeeded_sets_by_slug(
                    network_mode=config.street_network.profile,
                    scenario_id=None,
                )
            )
        except Exception:
            return False

    def latest_current_ingestion(
        self, project_id: ProjectId, fingerprint: str | None
    ) -> Any | None:
        for row in self._backend.run.list_for_project(project_id, limit=100):
            if row.kind not in _INGEST_RUN_KINDS:
                continue
            if row.status not in ("succeeded", "partial_success"):
                continue
            if (
                fingerprint is None
                or self._run_fingerprint(row, "map_layers") == fingerprint
            ):
                return row
        return None

    def latest_current_indicator_results(
        self, project_id: ProjectId, fingerprint: str | None
    ) -> Any | None:
        for row in self._backend.run.list_for_project(project_id, limit=100):
            if row.kind not in _INDICATOR_RUN_KINDS:
                continue
            if row.status not in ("succeeded", "partial_success"):
                continue
            if (
                fingerprint is None
                or self._run_fingerprint(row, "indicators") == fingerprint
            ):
                return row
        return None

    def _map_state(
        self,
        project_id: ProjectId,
        current: AnalysisFingerprints | None,
        built_run: Any | None,
        built_fingerprint: str | None,
    ) -> AnalysisComponentState:
        if current is None:
            return _component("incomplete")
        failed = self._latest_failed_current_run(
            project_id, current.map_layers, map_phase=True
        )
        if built_run is not None and built_fingerprint == current.map_layers:
            return _component("current", built_run)
        if failed is not None:
            return _component("failed", failed, ["previous_run_failed"])
        if built_run is None:
            return _component("missing", reason_codes=["missing_map_layers"])
        return _component(
            "stale", built_run, self._map_stale_reasons(project_id, built_run)
        )

    def _indicator_state(
        self,
        project_id: ProjectId,
        current: AnalysisFingerprints | None,
        built_run: Any | None,
    ) -> AnalysisComponentState:
        if current is None:
            return _component("incomplete")
        if (
            built_run is None
            or self._run_fingerprint(built_run, "map_layers") != current.map_layers
        ):
            return _component("stale", reason_codes=["missing_indicator_results"])
        # "Current" requires that every indicator a reconcile WOULD schedule is
        # already computed — not merely that some results exist. Two ways the two
        # diverge, both of which must leave "current" so the reconciler recomputes:
        #   * Maintenance "Delete indicator results" wipes the results but leaves
        #     the succeeded run-history row.
        #   * An interrupted indicator run (dev-server restart, kill) computes the
        #     direct producers, then its remaining tasks are reconciled to failed;
        #     8/52 land while the run row that preceded it still reads succeeded.
        # So compare the schedulable set (what /indicators/run would plan) against
        # the result sets actually present.
        computed, pending = self._indicator_progress(project_id, built_run)
        indicator_run = self.latest_current_indicator_results(
            project_id, current.indicators
        )
        if not pending and indicator_run is not None:
            return _component("current", indicator_run)
        # Work remains: schedulable indicators without a current result set. Report
        # non-current so the reconciler launches an indicator_computation run for the rest
        # ("missing" when nothing is computed, "stale" for a partial sweep).
        if pending:
            return _component(
                "stale" if computed else "missing",
                indicator_run,
                ["missing_indicator_results"],
            )
        # Nothing left to schedule, but no succeeded run matches the current
        # indicator settings → a failed retry, or settings changed since compute.
        failed = self._latest_failed_current_run(
            project_id, current.indicators, map_phase=False
        )
        if failed is not None:
            return _component("failed", failed, ["previous_run_failed"])
        any_indicator_run = self.latest_current_indicator_results(project_id, None)
        return _component("stale", any_indicator_run, ["indicator_settings_changed"])

    def _results_state(
        self,
        project_id: ProjectId,
        built_run: Any | None,
        indicator_status: AnalysisStatus,
        reason_codes: list[AnalysisReasonCode] | None = None,
    ) -> AnalysisComponentState:
        """What the Results view can show RIGHT NOW.

        Deliberately NOT the same verdict as ``indicators``. Editing a setting
        makes a compute necessary immediately, but the previous run's results are
        still stored and still worth showing — out of date, not gone. Hiding them
        is what made a settings edit read as "my work disappeared".

        Storage is checked BEFORE currency, not after. This component's whole job
        is to answer "is there something to paint", so it must never report
        ``current`` on the strength of a succeeded run row alone — Maintenance
        "Delete indicator results" leaves that row behind after wiping the sets,
        and the indicator verdict only notices because it reads the same storage.
        Promising a view that cannot render is the failure this component exists
        to prevent, in either direction.
        """
        if indicator_status == "incomplete":
            return _component("incomplete")
        produced_by = self.latest_current_indicator_results(project_id, None)
        if produced_by is None or not self._has_stored_results(project_id, built_run):
            return _component("missing", reason_codes=["missing_indicator_results"])
        if indicator_status == "current":
            return _component("current", produced_by)
        return _component("stale", produced_by, reason_codes or ["settings_changed"])

    def _has_stored_results(self, project_id: ProjectId, built_run: Any | None) -> bool:
        """Whether any indicator result set is actually stored and current.

        The cheap half of :meth:`_indicator_progress` — the presence read alone,
        without the planner — because "is there anything to paint?" is a different
        and much cheaper question than "is there anything left to schedule?".
        """
        config = self._config_for_run(built_run) if built_run is not None else None
        if config is None:
            return False
        try:
            project_backend = self._backend.open_project_backend(project_id)
            return bool(
                project_backend.indicator_result.current_succeeded_sets_by_slug(
                    network_mode=config.street_network.profile,
                    scenario_id=None,
                )
            )
        except Exception:
            # A read model must never raise — it powers a GET. Absent/locked
            # project DB → assume nothing is paintable rather than flapping.
            return False

    def _indicator_progress(
        self, project_id: ProjectId, built_run: Any
    ) -> tuple[bool, set[str]]:
        """``(any_computed, pending)`` for the ingest's travel mode, where
        ``pending`` is the schedulable indicator slugs that have no current
        succeeded result set. Mirrors exactly what an ``indicator_computation`` reconcile
        would plan (``resolve_indicator_run_args`` against the ingest config) minus
        what is already computed (``current_succeeded_sets_by_slug`` — the same
        presence signal ``GET /indicators`` trusts)."""
        from ghsci.indicators.planner import resolve_indicator_run_args

        config = self._config_for_run(built_run)
        if config is None:
            return (False, set())
        try:
            project_backend = self._backend.open_project_backend(project_id)
            computed = set(
                project_backend.indicator_result.current_succeeded_sets_by_slug(
                    network_mode=config.street_network.profile,
                    scenario_id=None,
                )
            )
            schedulable = set(
                resolve_indicator_run_args(config, project_backend).indicator_slugs
            )
        except Exception:
            # A read model must never raise (it powers a GET). An absent/locked
            # project DB → report no pending work so we fall back to the run-history
            # verdict rather than flapping the UI (the in-flight branch already
            # short-circuits the active-run case before we get here).
            return (False, set())
        return (bool(computed), schedulable - computed)

    def _latest_failed_current_run(
        self, project_id: ProjectId, fingerprint: str, *, map_phase: bool
    ) -> Any | None:
        kinds = _INGEST_RUN_KINDS if map_phase else _INDICATOR_RUN_KINDS
        key: Literal["map_layers", "indicators"] = (
            "map_layers" if map_phase else "indicators"
        )
        for row in self._backend.run.list_for_project(project_id, limit=50):
            if row.kind in kinds and row.status in ("failed", "cancelled"):
                if self._run_fingerprint(row, key) == fingerprint:
                    return row
        return None

    def _map_stale_reasons(
        self, project_id: ProjectId, built_run: Any
    ) -> list[AnalysisReasonCode]:
        reasons: list[AnalysisReasonCode] = ["settings_changed"]
        previous_config = self._config_for_run(built_run)
        draft = self._backend.project_config.get_draft(project_id)
        try:
            current_config = ProjectConfig.model_validate(draft)
        except Exception:
            return reasons
        if previous_config is not None:
            if _model_dict(previous_config.region) != _model_dict(
                current_config.region
            ):
                reasons.append("region_changed")
            if _model_dict(previous_config.sources.population) != _model_dict(
                current_config.sources.population
            ):
                reasons.append("population_source_changed")
        return list(dict.fromkeys(reasons))

    def _config_for_run(self, row: Any) -> ProjectConfig | None:
        try:
            snapshot = self._backend.project_config.get_snapshot(row.config_snapshot_id)
            return ProjectConfig.model_validate_json(snapshot.config_json)
        except Exception:
            return None

    def _run_fingerprint(
        self, row: Any | None, key: Literal["map_layers", "indicators"]
    ) -> str | None:
        """The fingerprint a historical run was launched under, RECOMPUTED from its
        immutable config snapshot with today's code.

        There used to be a read of a stamped ``intent_json["analysis_fingerprints"]``
        here, which nothing in the repo ever wrote — so this recompute was always
        the real behaviour, just not obviously. It is stated plainly now because it
        has a consequence: changing :meth:`compute_fingerprints` re-labels every
        historical run. Stamping the fingerprint at launch instead would freeze each
        verdict against the code that produced it — a real design decision, and a
        separate one.
        """
        if row is None:
            return None
        config = self._config_for_run(row)
        if config is None:
            return None
        fingerprints = self.compute_fingerprints(config)
        return (
            fingerprints.map_layers if key == "map_layers" else fingerprints.indicators
        )

    @staticmethod
    def _overall(
        map_status: AnalysisStatus, indicator_status: AnalysisStatus
    ) -> AnalysisStatus:
        order: tuple[AnalysisStatus, ...] = (
            "running",
            "failed",
            "incomplete",
            "stale",
            "missing",
        )
        for status in order:
            if map_status == status or indicator_status == status:
                return status
        return "current"


__all__ = [
    "AnalysisComponentState",
    "AnalysisFingerprints",
    "AnalysisReasonCode",
    "AnalysisScope",
    "AnalysisState",
    "AnalysisStateService",
    "AnalysisStatus",
]
