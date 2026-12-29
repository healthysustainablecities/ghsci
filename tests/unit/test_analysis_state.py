"""Tier 2 — the analysis-state verdicts, especially ``results`` vs ``indicators``.

``AnalysisStateService.get_state`` is the read model every freshness surface in
the app trusts: the nav, the dashboard card, the Results route guard. It reads
one authority — the workflow control plane's publications — so the fixtures
here are a real (tmp) ``SqliteControlPlane`` with published outputs, plus a
thin global-backend fake for the draft and the per-project result presence.

The distinction this file exists to hold: stored history and consumable output
are not the same thing. Invalidated result sets remain recoverable in storage,
while ``results.status`` prevents clients from treating them as current output.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.workflow import (
    PhaseOutputRow,
    PhaseRunRow,
    WorkflowRunRow,
)
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.testing import make_project_config
from ghsci.workflow.registry import build_default_registry

pytestmark = pytest.mark.unit

PROJECT_ID = ProjectId(UUID("11111111-1111-1111-1111-111111111111"))
NOW = datetime(2026, 7, 27, 9, 30, tzinfo=UTC)
CONFIG = make_project_config()
DATA = "data_preparation"
INDICATORS = "indicator_computation"
REPORTS = "report_generation"


def _impl() -> dict[str, Any]:
    return {
        "output_validator": lambda **kwargs: None,
    }


class _IndicatorResultRepo:
    def __init__(self, computed: set[str]) -> None:
        self._computed = computed

    def current_succeeded_sets_by_slug(
        self, *, network_mode: str, scenario_id: Any
    ) -> dict[str, Any]:
        return {slug: object() for slug in self._computed}


class _Backend:
    project_lifecycle = None

    def __init__(
        self,
        *,
        stored_results: set[str] | None,
        loader_codes: set[str] | None = None,
    ) -> None:
        self._stored_results = stored_results
        self._loader_codes = loader_codes or set()

    def open_project_backend(self, project_id: ProjectId) -> Any:
        if self._stored_results is None:
            raise RuntimeError("project database unavailable")

        loader_runs = [
            SimpleNamespace(details_json={"loader_code_version": code})
            for code in self._loader_codes
        ]

        class _Opened:
            indicator_result = _IndicatorResultRepo(
                cast(set[str], self._stored_results)
            )
            grid_layers = SimpleNamespace(readable=list)
            ingestion_run = SimpleNamespace(list_by_phase_run=lambda _id: loader_runs)

        return _Opened()


@pytest.fixture
def plane(tmp_path: Path) -> Any:
    instance = SqliteControlPlane(tmp_path / "global.sqlite")
    instance.project_config.save_draft(
        PROJECT_ID, name="LP", codename="lp", config={}, create_if_absent=True
    )
    yield instance
    instance.close()


def _service(
    plane: Any,
    *,
    stored_results: set[str] | None = None,
    draft: dict[str, Any] | None = None,
    reports: bool = False,
    loader_codes: set[str] | None = None,
) -> AnalysisStateService:
    plane.project_config.save_draft(
        PROJECT_ID,
        name="LP",
        codename="lp",
        config=draft if draft is not None else CONFIG.model_dump(mode="json"),
    )
    backend = _Backend(stored_results=stored_results, loader_codes=loader_codes)
    return AnalysisStateService(
        cast(Any, backend),
        control_plane=plane,
        phase_registry=build_default_registry(
            data_preparation=_impl(),
            indicator_computation=_impl(),
            report_generation=_impl() if reports else None,
        ),
    )


def _workflow(plane: Any, status: str = "succeeded") -> WorkflowRunRow:
    return plane.workflow.create_workflow(
        WorkflowRunRow(
            id=str(uuid4()),
            project_id=str(PROJECT_ID),
            scenario_id=None,
            scenario_key="",
            scope="required",
            start_phase=None,
            target_phase=INDICATORS,
            recompute_policy="if_changed",
            stop_after_phase=False,
            status=status,
            # No mirrored snapshot in this fixture; _built_config falls back to
            # the draft, which is the same CONFIG here.
            config_snapshot_id=None,
            workflow_definition_json={"phases": []},
            workflow_definition_hash="h",
            idempotency_key=None,
            request_fingerprint=None,
            created_by="tester",
            code_version="v1",
            trace_context=None,
            created_at=NOW,
        )
    )


def _phase(
    plane: Any,
    workflow_id: str,
    key: str,
    *,
    status: str,
    position: int,
    desired_fingerprint: str | None = None,
    warning_count: int = 0,
) -> PhaseRunRow:
    row = PhaseRunRow(
        id=str(uuid4()),
        workflow_run_id=workflow_id,
        phase_key=key,
        phase_version=1,
        position=position,
        status=status,
        desired_input_fingerprint=desired_fingerprint,
        warning_count=warning_count,
        created_at=NOW,
    )
    plane.workflow.create_phases([row])
    return row


def _publish(
    plane: Any,
    workflow_id: str,
    key: str,
    fingerprint: str,
    *,
    position: int,
    generation: int = 1,
    invalidates: Sequence[str] = (),
    warning_count: int = 0,
) -> PhaseRunRow:
    phase = _phase(
        plane,
        workflow_id,
        key,
        status="succeeded",
        position=position,
        warning_count=warning_count,
    )
    plane.phase_output.publish(
        PhaseOutputRow(
            id=str(uuid4()),
            project_id=str(PROJECT_ID),
            scenario_id=None,
            scenario_key="",
            phase_key=key,
            phase_version=1,
            generation=generation,
            phase_run_id=phase.id,
            input_fingerprint=fingerprint,
            created_at=NOW,
        ),
        invalidates=list(invalidates),
        now=NOW,
    )
    return phase


def _desired(service: AnalysisStateService) -> Any:
    return service.compute_fingerprints(CONFIG)


def test_everything_current_when_publications_match_and_results_exist(
    plane: Any,
) -> None:
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "current"
    assert state.indicators.status == "current"
    assert state.results.status == "current"
    assert state.overall_status == "current"
    assert state.results.completed_at is not None


def test_results_are_stale_not_missing_when_a_previous_run_produced_them(
    plane: Any,
) -> None:
    """A stored generation remains distinguishable from a never-run phase, but
    its stale verdict makes it unavailable to consumers."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, "superseded-fp", position=200)

    state = service.get_state(PROJECT_ID)

    assert state.indicators.status == "stale"
    assert state.results.status == "stale"
    assert state.overall_status == "stale"


def test_results_are_missing_when_the_stored_sets_were_deleted(plane: Any) -> None:
    """Maintenance 'Delete indicator results' wipes the sets but not history.
    Promising a view that cannot render is the failure this component
    prevents."""
    service = _service(plane, stored_results=set())
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)

    state = service.get_state(PROJECT_ID)

    assert state.indicators.status == "current"
    assert state.results.status == "missing"
    assert state.overall_status == "missing"


@pytest.mark.parametrize(
    ("error", "expected"),
    [(RuntimeError("disk"), "current"), (NotFoundError("no database"), "missing")],
)
def test_a_failed_read_is_unknown_not_missing(
    plane: Any, error: Exception, expected: str
) -> None:
    """A read that broke did not learn that there are no results, so it repeats what
    the indicator phase knows; a database that is not there does hold none."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)

    def fail(project_id: ProjectId) -> Any:
        raise error

    service._backend.open_project_backend = fail  # type: ignore[method-assign] # noqa: SLF001

    state = service.get_state(PROJECT_ID)

    assert (state.map_layers.status, state.indicators.status) == ("current",) * 2
    assert state.results.status == expected


def test_results_are_missing_when_nothing_was_ever_computed(plane: Any) -> None:
    service = _service(plane, stored_results=set())

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "missing"
    assert state.indicators.status == "missing"
    assert state.results.status == "missing"
    assert "missing_map_layers" in state.reasons


def test_a_rebuild_invalidates_previous_results_for_consumers(plane: Any) -> None:
    """Starting data preparation immediately makes downstream results stale."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    done = _workflow(plane)
    _publish(plane, done.id, DATA, desired.map_layers, position=100)
    _publish(plane, done.id, INDICATORS, desired.indicators, position=200)
    active = _workflow(plane, status="running")
    _phase(plane, active.id, DATA, status="running", position=100)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "running"
    assert state.overall_status == "running"
    assert state.active_run_id == active.id
    assert state.results.status == "stale"


def test_a_blocked_phase_surfaces_the_upstream_gap(plane: Any) -> None:
    """Indicators whose own fingerprint matches but whose prerequisite is stale
    are blocked — the actionable reason is the upstream gap, not 'settings'."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, "superseded-map-fp", position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "stale"
    assert state.indicators.status == "stale"
    assert "upstream_output_changed" in state.indicators.reason_codes


def test_a_partial_apply_is_not_reported_as_a_settings_change(plane: Any) -> None:
    """The draft was reverted, so the settings match the published output; what
    is stale is the store, which a run on other settings left half rewritten."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)
    assert plane.phase_output.invalidate_current(
        str(PROJECT_ID), "", DATA, now=NOW, reason="partial_apply"
    )

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "stale"
    assert state.map_layers.reason_codes == ["previous_run_failed"]


def test_a_partial_apply_and_a_draft_that_moved_on_says_both(plane: Any) -> None:
    """Reverting the draft leaves only the failed run to blame; changing it again
    after the failure is a settings change as well."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(
        plane,
        workflow.id,
        DATA,
        "digest-of-the-settings-it-was-built-from",
        position=100,
    )
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)
    assert plane.phase_output.invalidate_current(
        str(PROJECT_ID), "", DATA, now=NOW, reason="partial_apply"
    )

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.reason_codes == ["previous_run_failed", "settings_changed"]


@pytest.mark.parametrize(
    ("invalidation", "running", "reason"),
    [
        ("upstream_inputs_changed", False, "previous_run_failed"),
        ("upstream_source_changed", False, "previous_run_failed"),
        ("upstream_source_changed", True, "upstream_output_changed"),
        ("upstream_refresh_pending", True, "upstream_output_changed"),
        ("results_deleted", False, "missing_indicator_results"),
        ("project_reset", False, "missing_indicator_results"),
    ],
)
def test_stored_results_are_not_called_missing(
    plane: Any, invalidation: str, running: bool, reason: str
) -> None:
    """The settings match the published output. A run that was to replace it stopped
    first, or is still going: only removed results are missing."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)
    if running:
        active = _workflow(plane, status="running")
        _phase(plane, active.id, DATA, status="pending", position=100)
    assert plane.phase_output.invalidate_current(
        str(PROJECT_ID), "", INDICATORS, now=NOW, reason=invalidation
    )

    state = service.get_state(PROJECT_ID)

    assert state.indicators.status == "stale"
    assert state.indicators.reason_codes == [reason]


def _fetch_config() -> Any:
    from ghsci.settings.sources import SourceSelection

    return make_project_config(
        population=SourceSelection(
            loader="raster_grid_loader", preset="ghsl_ghs_pop_r2023a", params={}
        )
    )


def test_a_fetch_revision_alone_is_not_reported_as_a_settings_change(
    plane: Any,
) -> None:
    """After a deploy that changes what the population fetch returns, every project on
    it is out of date although nobody touched a setting: "A project setting changed"
    would be untrue. The output was published with the digest it had before the
    revision joined it, so the state compares against the digest without it."""
    config = _fetch_config()
    service = _service(
        plane, stored_results={"walkability"}, draft=config.model_dump(mode="json")
    )
    before_revision = service.compute_fingerprints(config, population_revisions=False)
    assert service.compute_fingerprints(config).map_layers != before_revision.map_layers
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, before_revision.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, before_revision.indicators, position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "stale"
    assert state.map_layers.reason_codes == ["population_source_changed"]


def test_a_changed_setting_on_top_of_a_fetch_revision_is_still_a_settings_change(
    plane: Any,
) -> None:
    config = _fetch_config()
    service = _service(
        plane, stored_results={"walkability"}, draft=config.model_dump(mode="json")
    )
    desired = service.compute_fingerprints(config)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, "built-from-other-settings", position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.reason_codes == ["settings_changed"]


def test_results_from_before_an_indicator_was_added_are_out_of_date(
    plane: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A release that adds one asks each project for one update of its indicators, not
    of its data: "All daily needs nearby" and the map of the temperature come with it."""
    from ghsci.indicators import config as indicator_config

    service = _service(plane, stored_results={"walkability"})
    now = indicator_config.indicator_settings_identities
    added = {"sp_all_daily_needs", "pct_all_daily_needs", "pop_pct_all_daily_needs"}
    with monkeypatch.context() as earlier:
        earlier.setattr(
            indicator_config,
            "indicator_settings_identities",
            lambda config: {k: v for k, v in now(config).items() if k not in added},
        )
        before = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, before.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, before.indicators, position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "current"
    assert state.indicators.status == "stale"


def test_a_failed_publication_is_visible_without_a_failed_phase(plane: Any) -> None:
    """A workflow can fail with every phase succeeded (its publication was
    abandoned). That failure must reach the read model — it used to vanish."""
    service = _service(plane, stored_results=set())
    desired = _desired(service)
    workflow = _workflow(plane, status="failed")
    phase = _phase(
        plane,
        workflow.id,
        DATA,
        status="succeeded",
        position=100,
        desired_fingerprint=desired.map_layers,
    )
    plane.workflow.set_publication_status(phase.id, status="failed")

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "failed"
    assert "previous_run_failed" in state.reasons


def test_failed_same_input_rerun_keeps_restored_generation_servable(
    plane: Any,
) -> None:
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    published = _workflow(plane)
    _publish(plane, published.id, DATA, desired.map_layers, position=100)
    _publish(plane, published.id, INDICATORS, desired.indicators, position=200)

    failed = _workflow(plane, status="failed")
    attempt = _phase(
        plane,
        failed.id,
        DATA,
        status="failed",
        position=100,
        desired_fingerprint=desired.map_layers,
    )

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "current"
    assert state.indicators.status == "current"
    assert state.results.status == "current"
    assert state.overall_status == "failed"
    assert state.last_failed_phase_run_id == attempt.id
    assert state.last_failed_phase == DATA


def test_an_invalid_draft_reports_incomplete_everywhere(plane: Any) -> None:
    service = _service(plane, draft={"name": "not a valid config"})

    state = service.get_state(PROJECT_ID)

    assert state.overall_status == "incomplete"
    assert state.map_layers.status == "incomplete"
    assert state.results.status == "incomplete"


def _analysed(plane: Any, service: AnalysisStateService) -> tuple[Any, Any]:
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)
    return desired, workflow


def test_reports_rendered_from_the_current_results_are_current(plane: Any) -> None:
    service = _service(plane, stored_results={"walkability"}, reports=True)
    desired, workflow = _analysed(plane, service)
    _publish(plane, workflow.id, REPORTS, desired.reports, position=300)

    state = service.get_state(PROJECT_ID)

    assert state.reports.status == "current"
    assert state.overall_status == "current"


def test_a_report_never_rendered_leaves_the_analysis_current(plane: Any) -> None:
    """A project analysed before the report phase existed: its report is
    missing, its map and results are not out of date for it."""
    service = _service(plane, stored_results={"walkability"}, reports=True)
    _analysed(plane, service)

    state = service.get_state(PROJECT_ID)

    assert state.reports.status == "missing"
    assert state.reports.reason_codes == ["missing_report"]
    assert state.overall_status == "current" and state.reasons == []


def test_editing_the_report_stales_only_the_report(plane: Any) -> None:
    service = _service(plane, stored_results={"walkability"}, reports=True)
    _, workflow = _analysed(plane, service)
    _publish(plane, workflow.id, REPORTS, "an-earlier-narrative", position=300)

    state = service.get_state(PROJECT_ID)

    assert state.reports.status == "stale"
    assert state.reports.reason_codes == ["settings_changed"]
    assert state.overall_status == "current" and state.reasons == []


def test_deleting_results_keeps_the_date_of_the_reports(plane: Any) -> None:
    """The deletion leaves the written reports where they are."""
    service = _service(plane, stored_results=set(), reports=True)
    desired, workflow = _analysed(plane, service)
    _publish(plane, workflow.id, REPORTS, desired.reports, position=300)
    for phase in (INDICATORS, REPORTS):
        plane.phase_output.invalidate_current(
            str(PROJECT_ID), "", phase, now=NOW, reason="results_deleted"
        )

    state = service.get_state(PROJECT_ID)

    assert state.indicators.completed_at is None
    assert state.reports.status == "stale" and state.reports.completed_at is not None


def test_a_running_report_phase_is_reported_as_running(plane: Any) -> None:
    service = _service(plane, stored_results={"walkability"}, reports=True)
    desired, workflow = _analysed(plane, service)
    _publish(plane, workflow.id, REPORTS, desired.reports, position=300)
    active = _workflow(plane, status="running")
    _phase(plane, active.id, REPORTS, status="running", position=300)

    assert service.get_state(PROJECT_ID).reports.status == "running"


def test_a_rebuild_makes_the_current_report_out_of_date(plane: Any) -> None:
    service = _service(plane, stored_results={"walkability"}, reports=True)
    desired, workflow = _analysed(plane, service)
    _publish(plane, workflow.id, REPORTS, desired.reports, position=300)
    active = _workflow(plane, status="running")
    _phase(plane, active.id, INDICATORS, status="running", position=200)

    assert service.get_state(PROJECT_ID).reports.status == "stale"


def test_a_failed_report_phase_fails_the_report(plane: Any) -> None:
    service = _service(plane, stored_results={"walkability"}, reports=True)
    desired, workflow = _analysed(plane, service)
    failed = _workflow(plane, status="failed")
    _phase(
        plane,
        failed.id,
        REPORTS,
        status="failed",
        position=300,
        desired_fingerprint=desired.reports,
    )

    state = service.get_state(PROJECT_ID)

    assert state.reports.status == "failed"
    assert state.last_failed_phase == REPORTS


def test_indicators_are_updating_once_preparation_hands_over(plane: Any) -> None:
    """A re-run's data preparation has published, and its indicator phase has not
    been readied yet (measured: 1-6 s later). The previous results will be
    replaced, so they must not read as current in between: the map painted the
    old choropleth there, then dropped it a poll later when the phase started."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    done = _workflow(plane)
    _publish(plane, done.id, DATA, desired.map_layers, position=100)
    _publish(plane, done.id, INDICATORS, desired.indicators, position=200)
    active = _workflow(plane, status="running")
    _phase(plane, active.id, DATA, status="succeeded", position=100)
    _phase(plane, active.id, INDICATORS, status="blocked", position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "current"
    assert state.indicators.status == "running"
    assert state.results.status == "running"


def test_a_run_waiting_to_start_leaves_its_results_current(plane: Any) -> None:
    """Nothing has been replaced while the run waits for capacity: the previous
    results stay on the map until its data preparation actually starts."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    done = _workflow(plane)
    _publish(plane, done.id, DATA, desired.map_layers, position=100)
    _publish(plane, done.id, INDICATORS, desired.indicators, position=200)
    active = _workflow(plane, status="running")
    _phase(plane, active.id, DATA, status="pending", position=100)
    _phase(plane, active.id, INDICATORS, status="blocked", position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "current"
    assert state.results.status == "current"


def test_indicators_are_updating_while_a_run_that_recomputes_them_prepares(
    plane: Any,
) -> None:
    """Once the run's data preparation has started, its indicator phase will
    replace the previous results; a preparation-only rebuild leaves them stale
    (test_a_rebuild_invalidates_previous_results_for_consumers)."""
    service = _service(plane, stored_results={"walkability"})
    desired = _desired(service)
    done = _workflow(plane)
    _publish(plane, done.id, DATA, desired.map_layers, position=100)
    _publish(plane, done.id, INDICATORS, desired.indicators, position=200)
    active = _workflow(plane, status="running")
    _phase(plane, active.id, DATA, status="running", position=100)
    _phase(plane, active.id, INDICATORS, status="blocked", position=200)

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status == "running"
    assert state.results.status == "running"
    # The results it will replace exist, whether or not they can be read now.
    assert state.results.completed_at is not None


@pytest.mark.parametrize("reason", ["results_deleted", "project_reset"])
def test_a_run_after_a_deletion_replaces_no_results(plane: Any, reason: str) -> None:
    """Also once its data preparation has published, which marks what follows it."""
    service = _service(plane, stored_results=None)
    desired = _desired(service)
    done = _workflow(plane)
    _publish(plane, done.id, DATA, desired.map_layers, position=100)
    _publish(plane, done.id, INDICATORS, desired.indicators, position=200)
    assert plane.phase_output.invalidate_current(
        str(PROJECT_ID), "", INDICATORS, now=NOW, reason=reason
    )
    active = _workflow(plane, status="running")
    _publish(
        plane,
        active.id,
        DATA,
        desired.map_layers,
        position=100,
        generation=2,
        invalidates=[INDICATORS],
    )
    _phase(plane, active.id, INDICATORS, status="running", position=200)

    results = service.get_state(PROJECT_ID).results

    assert results.status == "running" and results.completed_at is None


def test_a_first_run_replaces_no_results(plane: Any) -> None:
    active = _workflow(plane, status="running")
    _phase(plane, active.id, DATA, status="running", position=100)
    _phase(plane, active.id, INDICATORS, status="blocked", position=200)

    results = _service(plane, stored_results=set()).get_state(PROJECT_ID).results

    assert results.status == "running" and results.completed_at is None


def _never_run(plane: Any, service: AnalysisStateService) -> None:
    return None


def _all_current(plane: Any, service: AnalysisStateService) -> None:
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)


def _indicators_superseded(plane: Any, service: AnalysisStateService) -> None:
    desired = _desired(service)
    workflow = _workflow(plane)
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, "superseded-fp", position=200)


def _preparing(plane: Any, service: AnalysisStateService) -> None:
    active = _workflow(plane, status="running")
    _phase(plane, active.id, DATA, status="running", position=100)
    _phase(plane, active.id, INDICATORS, status="blocked", position=200)


def _failed_on_current_settings(plane: Any, service: AnalysisStateService) -> None:
    failed = _workflow(plane, status="failed")
    _phase(
        plane,
        failed.id,
        DATA,
        status="failed",
        position=100,
        desired_fingerprint=_desired(service).map_layers,
    )


@pytest.mark.parametrize(
    ("seed", "draft", "expected"),
    [
        (_never_run, None, "missing"),
        (_all_current, None, "current"),
        (_indicators_superseded, None, "stale"),
        (_preparing, None, "running"),
        (_failed_on_current_settings, None, "failed"),
        (_never_run, {"name": "not a valid config"}, "incomplete"),
    ],
)
def test_the_project_list_status_is_the_overview_verdict(
    plane: Any,
    seed: Any,
    draft: dict[str, Any] | None,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The home page's cards and the Overview must never disagree: both read the
    same decision. The list only skips the stored-results lookup, which would
    open every project's own database."""
    stored = set() if seed is _never_run else {"walkability"}
    service = _service(plane, stored_results=stored, draft=draft)
    seed(plane, service)
    overview = service.get_state(PROJECT_ID).overall_status

    # Recorded, not raised: the impact preview swallows whatever fails in it.
    # That preview hashes the deployed code, seconds of it after a restart.
    calls: list[str] = []
    service._backend.open_project_backend = (  # noqa: SLF001
        lambda project_id: calls.append("project database")
    )
    monkeypatch.setattr(
        "ghsci.assets.impact.impact", lambda *_, **__: calls.append("impact") or {}
    )
    statuses = service.overall_statuses(
        {PROJECT_ID: draft if draft is not None else CONFIG.model_dump(mode="json")}
    )

    assert calls == []
    assert overview == expected
    assert statuses == {PROJECT_ID: expected}


def test_last_run_times_count_finished_runs_of_any_outcome(plane: Any) -> None:
    service = _service(plane)
    done = _workflow(plane)
    plane.workflow.set_workflow_status(
        done.id, status="succeeded", completed_at=NOW.replace(hour=10)
    )
    failed = _workflow(plane, status="failed")
    plane.workflow.set_workflow_status(
        failed.id, status="failed", completed_at=NOW.replace(hour=11)
    )
    _workflow(plane, status="running")  # still going: not a finished run

    assert service.last_run_times() == {str(PROJECT_ID): NOW.replace(hour=11)}


def test_a_project_whose_run_left_something_out_has_missing_data(plane: Any) -> None:
    service = _service(plane)
    assert service.with_missing_data([PROJECT_ID]) == set()  # never run

    run = _workflow(plane)
    _publish(plane, run.id, DATA, "map", position=100)
    _publish(plane, run.id, INDICATORS, "indicators", position=200)
    assert service.with_missing_data([PROJECT_ID]) == set()

    partial = _workflow(plane)
    _publish(
        plane, partial.id, DATA, "map", position=100, generation=2, warning_count=2
    )
    assert service.with_missing_data([PROJECT_ID]) == {PROJECT_ID}


def test_missing_data_outlasts_a_later_run_of_another_phase(plane: Any) -> None:
    """A run of the report alone repeats no data preparation: what that left out is
    still missing, until a run that prepares the data again has it all."""
    service = _service(plane)
    first = _workflow(plane)
    _publish(plane, first.id, DATA, "map", position=100, warning_count=1)

    report = _workflow(plane)
    _phase(plane, report.id, REPORTS, status="succeeded", position=100)
    assert service.with_missing_data([PROJECT_ID]) == {PROJECT_ID}

    again = _workflow(plane)
    _publish(plane, again.id, DATA, "map", position=100, generation=2)
    assert service.with_missing_data([PROJECT_ID]) == set()


def test_a_stale_map_lists_what_a_run_would_redo_and_a_current_one_nothing(
    plane: Any,
) -> None:
    """The impact preview rides on the components that are not current: the
    node whose settings moved will update, and what reads it will be checked."""
    from ghsci.settings import RegionFromBounds

    snapshot = plane.project_config.create_snapshot(
        PROJECT_ID, CONFIG, source="api", code_version="v1"
    )
    built = _service(plane, stored_results={"walkability"})
    desired = _desired(built)
    workflow = plane.workflow.create_workflow(
        _workflow(plane).model_copy(
            update={"id": str(uuid4()), "config_snapshot_id": str(snapshot.id)}
        )
    )
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)
    assert built.get_state(PROJECT_ID).map_layers.affected == []

    moved = CONFIG.model_copy(
        update={"region": RegionFromBounds(bbox=(0.1, 0.1, 0.6, 0.6), buffer_m=0.0)}
    )
    state = _service(
        plane, stored_results={"walkability"}, draft=moved.model_dump(mode="json")
    ).get_state(PROJECT_ID)

    assert state.map_layers.status == "stale"
    first = state.map_layers.affected[0]
    assert (first.node, first.status, first.reason_codes) == (
        "loader:region",
        "will_update",
        ["region_changed"],
    )
    assert {a.status for a in state.map_layers.affected[1:]} == {"will_check"}


def test_a_build_that_recorded_its_code_is_checked_only_where_that_code_moved(
    plane: Any,
) -> None:
    """The fixture's build ran on commit ``v1``, not the deployed one. Without
    the loaders' own code identities that alone lists every step as
    ``code_changed``; with them, recorded in the build's ingestion runs and equal
    to the deployed ones, no step is listed for it."""
    from ghsci.assets.impact import deployed_codes
    from ghsci.settings import RegionFromBounds

    snapshot = plane.project_config.create_snapshot(
        PROJECT_ID, CONFIG, source="api", code_version="v1"
    )
    desired = _desired(_service(plane, stored_results={"walkability"}))
    workflow = plane.workflow.create_workflow(
        _workflow(plane).model_copy(
            update={"id": str(uuid4()), "config_snapshot_id": str(snapshot.id)}
        )
    )
    _publish(plane, workflow.id, DATA, desired.map_layers, position=100)
    _publish(plane, workflow.id, INDICATORS, desired.indicators, position=200)
    moved = CONFIG.model_copy(
        update={"region": RegionFromBounds(bbox=(0.1, 0.1, 0.6, 0.6), buffer_m=0.0)}
    ).model_dump(mode="json")
    loader_codes = {
        code
        for node, code in deployed_codes(CONFIG).items()
        if node.startswith("loader:")
    }

    def reasons(**kwargs: Any) -> set[str]:
        state = _service(
            plane, stored_results={"walkability"}, draft=moved, **kwargs
        ).get_state(PROJECT_ID)
        return {code for a in state.map_layers.affected for code in a.reason_codes}

    assert "code_changed" in reasons()
    assert "code_changed" not in reasons(loader_codes=loader_codes)


def test_a_failed_report_phase_leaves_the_analysis_current(plane: Any) -> None:
    """The report's failure is the report's own verdict: the map and the results
    it was to be rendered from are still current, and so is the project."""
    from ghsci.api.routes.layers import _analysis_data_state
    from ghsci.api.workspace import _actions

    service = _service(plane, stored_results={"walkability"}, reports=True)
    desired, _ = _analysed(plane, service)
    failed = _workflow(plane, status="failed")
    culprit = _phase(
        plane,
        failed.id,
        REPORTS,
        status="failed",
        position=300,
        desired_fingerprint=desired.reports,
    )

    state = service.get_state(PROJECT_ID)
    listed = service.overall_statuses({PROJECT_ID: CONFIG.model_dump(mode="json")})
    data_state = _analysis_data_state(
        service._backend,  # noqa: SLF001
        plane,
        service._phase_registry,  # noqa: SLF001
        PROJECT_ID,
    )[0]

    assert state.reports.status == "failed"
    assert state.reports.run_id == culprit.id
    assert state.reports.reason_codes == ["previous_run_failed"]
    assert (state.last_failed_phase, state.last_failed_phase_run_id) == (
        REPORTS,
        culprit.id,
    )
    assert data_state == "current"
    assert state.overall_status == "current" and state.reasons == []
    assert listed == {PROJECT_ID: "current"}
    assert _actions(state, configured=True) == ["rerun_workflow"]
