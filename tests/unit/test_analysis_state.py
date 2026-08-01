"""Tier 2 — the analysis-state verdicts, especially ``results`` vs ``indicators``.

``AnalysisStateService.get_state`` is the read model every freshness surface in
the app trusts: the nav, the dashboard card, the Results route guard. Until now
it had no direct unit coverage — the only test file for this module covered
``compute_fingerprints`` alone — so the ~190 lines deciding *which* of the six
statuses each component reports were unpinned.

The distinction this file exists to hold: ``indicators`` answers "is a compute
needed?" while ``results`` answers "is there anything to look at right now?".
They are NOT the same question, and collapsing them (``results=indicator_state``,
as the module used to do) is what made a settings edit read as "my previous work
disappeared" — the previous run's results are still stored and still worth
showing, out of date rather than gone.

The fakes below are deliberately thin. ``_indicator_progress`` and
``_has_stored_results`` both swallow exceptions by design (a read model powering
a GET must never raise), so a fake that omits the project backend exercises the
degraded path, and one that supplies it exercises the normal one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.interfaces.run import RunKind, RunRow, RunStatus
from ghsci.testing import make_project_config

PROJECT_ID = ProjectId(UUID("11111111-1111-1111-1111-111111111111"))
SNAPSHOT_ID = ConfigSnapshotId(UUID("22222222-2222-2222-2222-222222222222"))
BUILT_AT = datetime(2026, 7, 27, 9, 30, tzinfo=UTC)
COMPUTED_AT = datetime(2026, 7, 27, 10, 15, tzinfo=UTC)

CONFIG = make_project_config()


def _run(
    kind: RunKind,
    status: RunStatus = "succeeded",
    completed_at: datetime | None = COMPUTED_AT,
) -> RunRow:
    return RunRow(
        id=RunId(uuid4()),
        project_id=PROJECT_ID,
        config_snapshot_id=SNAPSHOT_ID,
        kind=kind,
        status=status,
        completed_at=completed_at,
        created_by="test",
        code_version="test",
        created_at=BUILT_AT,
    )


class _Snapshot:
    """Just enough of ``ConfigSnapshot`` for ``_config_for_run``."""

    config_json = CONFIG.model_dump_json()


class _ProjectConfigRepo:
    def __init__(self, draft: dict[str, Any] | None) -> None:
        self._draft = draft

    def get_project(self, project_id: ProjectId) -> object:
        return object()

    def get_draft(self, project_id: ProjectId) -> dict[str, Any] | None:
        return self._draft

    def get_snapshot(self, snapshot_id: ConfigSnapshotId) -> _Snapshot:
        return _Snapshot()


class _RunRepo:
    def __init__(self, rows: list[RunRow], in_flight: RunRow | None) -> None:
        self._rows = rows
        self._in_flight = in_flight

    def find_in_flight(self, project_id: ProjectId, scenario_id: Any) -> RunRow | None:
        return self._in_flight

    def list_for_project(
        self, project_id: ProjectId, *, limit: int = 50, kind: Any = None
    ) -> list[RunRow]:
        return self._rows[:limit]


class _IndicatorResultRepo:
    def __init__(self, computed: set[str]) -> None:
        self._computed = computed

    def current_succeeded_sets_by_slug(
        self, *, network_mode: str, scenario_id: Any
    ) -> dict[str, Any]:
        return {slug: object() for slug in self._computed}


class _Backend:
    def __init__(
        self,
        *,
        rows: list[RunRow],
        draft: dict[str, Any] | None,
        stored_results: set[str] | None,
        in_flight: RunRow | None = None,
    ) -> None:
        self.project_config = _ProjectConfigRepo(draft)
        self.run = _RunRepo(rows, in_flight)
        self._stored_results = stored_results

    def open_project_backend(self, project_id: ProjectId) -> Any:
        if self._stored_results is None:
            raise RuntimeError("project database unavailable")

        class _Opened:
            indicator_result = _IndicatorResultRepo(
                cast(set[str], self._stored_results)
            )

        return _Opened()


def _service(
    *,
    rows: list[RunRow],
    stored_results: set[str] | None = None,
    draft: dict[str, Any] | None = None,
    in_flight: RunRow | None = None,
) -> AnalysisStateService:
    backend = _Backend(
        rows=rows,
        draft=draft if draft is not None else CONFIG.model_dump(mode="json"),
        stored_results=stored_results,
        in_flight=in_flight,
    )
    return AnalysisStateService(cast(Any, backend))


@pytest.mark.unit
def test_results_are_stale_not_missing_when_a_previous_run_produced_them() -> None:
    """The whole point: a settings edit must not hide the previous results.

    The map is built and indicators were computed, but the schedulable set no
    longer matches, so ``indicators`` is non-current. ``results`` must still
    report the stored set — with the run and the time that produced it, so the
    UI can say *when* what is on screen was computed.
    """
    ingest = _run("data_preparation")
    compute = _run("indicator_computation")
    # The draft disables an indicator, so the indicator fingerprint no longer
    # matches the one the stored results were computed under — the ordinary
    # "I changed a setting" case. The map payload is untouched, so only the
    # indicator side goes non-current.
    edited = CONFIG.model_copy(
        update={"indicators": CONFIG.indicators.model_copy(update={"disabled": ["x"]})}
    )
    service = _service(
        rows=[compute, ingest],
        stored_results={"population_per_sqkm"},
        draft=edited.model_dump(mode="json"),
    )

    state = service.get_state(PROJECT_ID)

    assert state.indicators.status != "current"
    assert state.results.status == "stale"
    assert state.results.run_id == str(compute.id)
    assert state.results.completed_at == COMPUTED_AT


@pytest.mark.unit
def test_results_are_missing_when_the_stored_sets_were_deleted() -> None:
    """Maintenance "Delete indicator results" leaves the succeeded run row behind.

    A run row is therefore not evidence that anything is paintable — the stored
    sets are. Without this discriminator the view would promise results it cannot
    render.
    """
    service = _service(
        rows=[_run("indicator_computation"), _run("data_preparation")],
        stored_results=set(),
    )

    state = service.get_state(PROJECT_ID)

    assert state.results.status == "missing"
    assert state.results.run_id is None


@pytest.mark.unit
def test_results_are_missing_when_nothing_was_ever_computed() -> None:
    """Ingest done, no compute yet — the genuine empty state."""
    service = _service(
        rows=[_run("data_preparation")], stored_results={"population_per_sqkm"}
    )

    state = service.get_state(PROJECT_ID)

    assert state.results.status == "missing"


@pytest.mark.unit
def test_a_rebuild_keeps_the_previous_results_visible() -> None:
    """An in-flight ingest does not delete results, so they stay viewable.

    Reporting ``missing`` here would blank the map for the ~15 minutes a
    city-sized rebuild takes, for data that is still perfectly on disk.
    """
    compute = _run("indicator_computation")
    service = _service(
        rows=[compute, _run("data_preparation")],
        stored_results={"population_per_sqkm"},
        in_flight=_run("data_preparation", status="running", completed_at=None),
    )

    state = service.get_state(PROJECT_ID)

    assert state.overall_status == "running"
    assert state.map_layers.status == "running"
    assert state.results.status == "stale"
    assert state.results.run_id == str(compute.id)


@pytest.mark.unit
def test_a_succeeded_partial_data_preparation_counts_as_a_built_map() -> None:
    """``partial_data_preparation`` is an ingest kind everywhere else, including the in-flight
    branch — excluding it here made a succeeded partial re-ingest invisible, so the
    map reported ``missing`` on data that exists."""
    service = _service(rows=[_run("partial_data_preparation")], stored_results=set())

    state = service.get_state(PROJECT_ID)

    assert state.map_layers.status != "missing"
    assert state.map_layers.completed_at == COMPUTED_AT


@pytest.mark.unit
def test_an_invalid_draft_reports_incomplete_everywhere() -> None:
    """A draft that will not validate cannot be fingerprinted, so no component can
    claim currency — including ``results``, which must not advertise a view built
    from settings that no longer parse."""
    service = _service(rows=[], draft={"name": "only a name"})

    state = service.get_state(PROJECT_ID)

    assert state.overall_status == "incomplete"
    assert state.map_layers.status == "incomplete"
    assert state.indicators.status == "incomplete"
    assert state.results.status == "incomplete"


@pytest.mark.unit
def test_the_read_model_survives_an_unavailable_project_database() -> None:
    """``get_state`` powers a GET polled every 1.5 s during a run. An absent or
    locked project DB must degrade to a verdict, never raise."""
    service = _service(
        rows=[_run("indicator_computation"), _run("data_preparation")],
        stored_results=None,
    )

    state = service.get_state(PROJECT_ID)

    assert state.results.status == "missing"
