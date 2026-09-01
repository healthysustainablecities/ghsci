"""Tier 2 — the release sweep's oracle.

These functions decide whether a real city run passed. If one of them is wrong,
the sweep reports green while the pipeline is broken, which is worse than no
sweep at all — and that is not hypothetical: the first version of
``enough_indicators_computed`` demanded that all 49 catalog indicators compute,
which fails every region that has no GTFS feed for entirely correct reasons.

So each invariant is pinned from both sides: it fires on the defect it exists
for, and it stays quiet on the legitimate case that most resembles it.
"""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from ghsci.indicators import indicator_registry
from tests.sweep.invariants import (
    duration_within_ceiling,
    failures_carry_a_usable_incident,
    idempotent_rerun_is_nothing_to_do,
    layers_render,
    results_match_running_code,
    some_indicators_computed,
    terminal_status_ok,
    values_within_declared_bounds,
)
from tests.sweep.models import (
    CaseRecord,
    IndicatorSummary,
    KnownIssue,
    LayerSummary,
    StatusObservation,
)

pytestmark = pytest.mark.unit

BOUNDED_SLUG = "pct_access_500m_convenience_score"  # 0.0 .. 100.0


def _record(**overrides: object) -> CaseRecord:
    base: dict[str, object] = {
        "case_key": "x/baseline",
        "region_key": "x",
        "variant": "baseline",
        "project_id": "00000000-0000-0000-0000-000000000000",
        "started_at": "2026-01-01T00:00:00+00:00",
        "status": "succeeded",
        "rerun_status": "nothing_to_do",
    }
    return CaseRecord.model_validate({**base, **overrides})


def _layer(slug: str, **overrides: object) -> LayerSummary:
    return LayerSummary.model_validate({"type_slug": slug, **overrides})


# --- terminal status ---------------------------------------------------


def test_a_resumed_case_counts_as_a_pass() -> None:
    """``nothing_to_do`` means the work succeeded in an earlier invocation. If
    this read as a failure, every second run of the sweep would go red."""
    assert terminal_status_ok(_record(status="nothing_to_do")).ok


def test_a_failed_workflow_is_not_ok() -> None:
    assert not terminal_status_ok(_record(status="failed")).ok


def test_a_driver_error_is_not_ok_even_when_the_status_looks_fine() -> None:
    assert not terminal_status_ok(_record(status="succeeded", error="boom")).ok


# --- declared bounds ---------------------------------------------------


def test_the_bounded_fixture_slug_still_declares_the_bounds_assumed_here() -> None:
    spec = indicator_registry.get_spec(BOUNDED_SLUG)
    assert (spec.valid_min, spec.valid_max) == (0.0, 100.0)


@pytest.mark.parametrize(
    ("low", "high"),
    [(-0.5, 50.0), (0.0, 100.5), (-1.0, 101.0)],
)
def test_values_outside_the_declared_range_fail(low: float, high: float) -> None:
    record = _record(
        indicators=[
            IndicatorSummary(
                slug=BOUNDED_SLUG,
                result_grain="grid_cell",
                computed=True,
                non_null=2,
                min_value=low,
                max_value=high,
            )
        ]
    )
    assert not values_within_declared_bounds(record).ok


def test_values_on_the_boundary_pass() -> None:
    """Inclusive. Most of these indicators legitimately saturate at 0 or 100,
    and an exclusive reading would fail almost every real city."""
    record = _record(
        indicators=[
            IndicatorSummary(
                slug=BOUNDED_SLUG,
                result_grain="grid_cell",
                computed=True,
                non_null=2,
                min_value=0.0,
                max_value=100.0,
            )
        ]
    )
    assert values_within_declared_bounds(record).ok


def test_local_walkability_has_no_lower_bound() -> None:
    """Regression: it is a mean of z-scores, so anywhere below the city mean is
    negative — real Monaco cells reach -10.6. It silently inherited a
    ``valid_min=0.0`` rollup default while its own input and its own
    region-grain sibling both declared none, and the sweep caught it on the
    first city it ever ran."""
    assert indicator_registry.get_spec("local_walkability").valid_min is None


def test_sample_point_grain_is_not_bounds_checked() -> None:
    """Deliberately out of scope: that grain runs to hundreds of thousands of
    rows per indicator, and region + grid_cell catch the same class of bug."""
    record = _record(
        indicators=[
            IndicatorSummary(
                slug=BOUNDED_SLUG,
                result_grain="sample_point",
                computed=True,
                non_null=1,
                min_value=-999.0,
                max_value=999.0,
            )
        ]
    )
    assert values_within_declared_bounds(record).ok


# --- layers ------------------------------------------------------------


def test_utm_metre_coordinates_are_caught() -> None:
    """THE check this invariant exists for. ``sample_point`` is stored in the
    network's metric CRS; a reader that assumes EPSG:4326 emits UTM metres and
    the map tile silently 204s — features exist, nothing renders, and every
    other invariant stays green."""
    record = _record(
        layers=[
            _layer(
                "sample_point",
                count=10,
                geojson_features=10,
                lon_min=699_000.0,
                lon_max=702_000.0,
                lat_min=4_800_000.0,
                lat_max=4_803_000.0,
            )
        ]
    )
    result = layers_render(record)
    assert not result.ok
    assert "outside lon/lat range" in result.detail


def test_a_layer_claiming_features_but_returning_none_is_caught() -> None:
    record = _record(layers=[_layer("poi", count=411, geojson_features=0)])
    assert not layers_render(record).ok


def test_real_lon_lat_coordinates_pass() -> None:
    record = _record(
        layers=[
            _layer(
                "sample_point",
                count=6490,
                geojson_features=6490,
                lon_min=7.409,
                lon_max=7.438,
                lat_min=43.724,
                lat_max=43.751,
            )
        ]
    )
    assert layers_render(record).ok


def test_a_legitimately_empty_layer_passes() -> None:
    """Zero features is legitimate for some AOI — that is exactly why the
    loaders declare ``expected_min_features=0``. The region-specific floor is
    what expresses "this city should have some"."""
    record = _record(layers=[_layer("open_space", count=0, geojson_features=0)])
    assert layers_render(record).ok


# --- indicator presence -----------------------------------------------


def test_missing_pt_indicators_do_not_fail_the_run() -> None:
    """No GTFS feed means GtfsLoader is not in the chain, so PT indicators are
    unschedulable. A feasibility omission, not a failure — and the reason the
    original "all 49 computed" check had to go."""
    record = _record(
        indicators=[
            IndicatorSummary(slug=f"s{i}", result_grain="region", computed=i < 43)
            for i in range(55)
        ]
    )
    assert some_indicators_computed(record).ok


def test_a_run_that_computed_nothing_fails() -> None:
    record = _record(
        indicators=[
            IndicatorSummary(slug=f"s{i}", result_grain="region", computed=False)
            for i in range(55)
        ]
    )
    assert not some_indicators_computed(record).ok


def test_no_indicator_catalog_at_all_fails() -> None:
    assert not some_indicators_computed(_record()).ok


# --- idempotency -------------------------------------------------------


def test_a_rerun_that_did_work_fails_the_idempotency_probe() -> None:
    assert not idempotent_rerun_is_nothing_to_do(_record(rerun_status="running")).ok


# --- failure quality ---------------------------------------------------


def test_a_green_case_passes_the_incident_check_vacuously() -> None:
    assert failures_carry_a_usable_incident(_record()).ok


def test_a_failed_case_with_no_diagnostics_fails() -> None:
    assert not failures_carry_a_usable_incident(_record(status="failed")).ok


@pytest.mark.parametrize(
    "root",
    [
        {"user_message": "", "error_code": "osm_fetch_failed"},
        {"user_message": "Could not reach Geofabrik.", "error_code": ""},
        {},
    ],
)
def test_a_failure_a_tester_cannot_act_on_fails(root: dict[str, str]) -> None:
    """The beta audience is non-developers. A failure with no readable message
    or no error code is a tester lost for good."""
    record = _record(
        status="failed",
        diagnostics=[{"phase_key": "data_preparation", "root_incident": root}],
    )
    assert not failures_carry_a_usable_incident(record).ok


def test_a_failure_with_a_usable_incident_passes() -> None:
    record = _record(
        status="failed",
        diagnostics=[
            {
                "phase_key": "data_preparation",
                "root_incident": {
                    "user_message": "Could not reach Geofabrik. Try again later.",
                    "error_code": "osm_fetch_failed",
                },
            }
        ],
    )
    assert failures_carry_a_usable_incident(record).ok


# --- hang detection ----------------------------------------------------


def test_a_phase_over_the_ceiling_is_flagged() -> None:
    record = _record(
        observations=[
            StatusObservation(
                kind="phase", key="data_preparation", status="running", at_s=0.0
            ),
            StatusObservation(
                kind="phase", key="data_preparation", status="succeeded", at_s=4000.0
            ),
        ]
    )
    assert not duration_within_ceiling(record).ok


def test_a_normal_run_is_not_flagged() -> None:
    record = _record(
        duration_s=214.0,
        observations=[
            StatusObservation(
                kind="phase", key="data_preparation", status="running", at_s=2.0
            ),
            StatusObservation(
                kind="phase", key="data_preparation", status="succeeded", at_s=194.0
            ),
        ],
    )
    assert duration_within_ceiling(record).ok


# --- stale results -----------------------------------------------------


def test_a_resumed_case_from_older_code_is_caught() -> None:
    """The one way this sweep could actively mislead. Phase freshness is derived
    from the config alone, so editing an indicator kernel leaves every phase
    `current`; the next run answers `nothing_to_do` in milliseconds and reports
    green over results the current code never produced."""
    record = _record(
        status="nothing_to_do",
        server_code_version="def456/0.1.0",
        results_code_version="abc123/0.1.0",
    )
    result = results_match_running_code(record)
    assert not result.ok
    assert "--force" in result.detail


def test_a_resumed_case_from_the_same_code_passes() -> None:
    record = _record(
        status="nothing_to_do",
        server_code_version="abc123/0.1.0",
        results_code_version="abc123/0.1.0",
    )
    assert results_match_running_code(record).ok


def test_a_case_that_actually_ran_is_never_stale() -> None:
    """It was, by definition, run by the code that is running."""
    record = _record(
        status="succeeded",
        server_code_version="def456/0.1.0",
        results_code_version="abc123/0.1.0",
    )
    assert results_match_running_code(record).ok


# --- known-issue waivers -----------------------------------------------


def _issue(**overrides: object) -> KnownIssue:
    base: dict[str, object] = {
        "reason": "upstream outage",
        "owner": "someone",
        "expires_on": date(2026, 9, 1),
    }
    return KnownIssue.model_validate({**base, **overrides})


def test_a_waiver_matches_only_its_own_case() -> None:
    issue = _issue(
        region_key="podgorica", variant="baseline", invariant="layers_render"
    )
    assert issue.matches("podgorica", "baseline", "layers_render")
    assert not issue.matches("monaco", "baseline", "layers_render")
    assert not issue.matches("podgorica", "unbuffered", "layers_render")
    assert not issue.matches("podgorica", "baseline", "terminal_status_ok")


def test_wildcards_waive_a_whole_region() -> None:
    """During an upstream outage you want one line, not one per broken check."""
    issue = _issue(region_key="reykjavik")
    assert issue.matches("reykjavik", "baseline", "terminal_status_ok")
    assert issue.matches("reykjavik", "unbuffered", "layers_render")
    assert not issue.matches("monaco", "baseline", "terminal_status_ok")


def test_a_waiver_expires() -> None:
    """The point of the ledger. An open-ended waiver is permanent silence with
    extra steps, so the expiry has to actually bite."""
    issue = _issue(expires_on=date(2026, 9, 1))
    assert not issue.is_expired(date(2026, 8, 31))
    assert not issue.is_expired(date(2026, 9, 1))
    assert issue.is_expired(date(2026, 9, 2))


def test_a_waiver_needs_a_reason_and_an_owner() -> None:
    """An unowned or unexplained waiver is never revisited, so it cannot be
    written in the first place."""
    for missing in ({"reason": ""}, {"owner": ""}):
        with pytest.raises(ValidationError):
            _issue(**missing)


def test_the_idempotency_probe_is_not_asserted_on_a_failed_case() -> None:
    """A failed workflow published nothing, so the driver never runs the probe —
    a re-POST there would start real work rather than answer a question.
    Asserting anyway turned Reykjavik's one publication bug into four red
    invariants and buried the cause under the cascade."""
    record = _record(status="failed", rerun_status=None)
    assert idempotent_rerun_is_nothing_to_do(record).ok


def test_values_that_could_not_be_read_are_not_treated_as_passing() -> None:
    """A `/values` endpoint that 409s past its retry budget leaves non_null at
    zero. Without this the bounds loop skips the slug entirely and the case goes
    green having checked nothing — the quietest way for the oracle to lie."""
    record = _record(
        indicators=[
            IndicatorSummary(
                slug=BOUNDED_SLUG,
                result_grain="grid_cell",
                computed=True,
                error="values unavailable",
            )
        ]
    )
    result = values_within_declared_bounds(record)
    assert not result.ok
    assert "values unavailable" in result.detail
