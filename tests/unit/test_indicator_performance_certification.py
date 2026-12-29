from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from ghsci.indicators import indicator_registry
from ghsci.indicators.execution_class import execution_class_for_spec
from tests.perf.certify_indicator_execution import (
    ComparisonThresholds,
    catalog_execution_inventory,
    compare_reports,
)

# Without this these four tests are selected by NO target: pytest.ini sets
# --strict-markers and `make test-unit` filters `-m unit`, so an unmarked file
# under tests/unit/ is silently dead. These were dead from the day they landed.
pytestmark = pytest.mark.unit


def _report() -> dict[str, Any]:
    return {
        "fixture_identity": "fixture",
        "indicator_slug": "local_walkability",
        "execution_class": "relational_rollup.mean",
        "canonical_structure_sha256": "structure",
        "canonical_results": [
            ["feature", "numeric", 1.0, None, None, "index", "ok", None, "ok"]
        ],
        "result_rows": 13_000,
        "summary": {
            "median_wall_seconds": 100.0,
            "p95_wall_seconds": 100.0,
            "median_incremental_peak_rss_bytes": 8_000,
            "median_fingerprint_inputs_seconds": 30.0,
        },
    }


def test_rollup_catalog_is_classified_by_shared_execution_pattern() -> None:
    assert (
        execution_class_for_spec(
            indicator_registry.get("local_walkability").__indicator_spec__
        )
        == "relational_rollup.mean"
    )
    assert (
        execution_class_for_spec(
            indicator_registry.get("pop_walkability").__indicator_spec__
        )
        == "relational_rollup.weighted_mean"
    )

    inventory = catalog_execution_inventory()
    # The eight destination maps are direct grid computations. The four
    # scientifically pedestrian sample-to-grid metrics are mean rollups, and so is
    # the public transport map: its legacy form is the mean of the per-point maximum
    # (``sp_access_pt_any_score``), read as a grouped mean next to its two sources.
    # ... and the four unweighted regional means of the ``local_*`` grid indicators
    # (S4.2), a plain grouped mean at the region.
    # ... and the share of a cell's points with all daily needs.
    assert len(inventory["relational_rollup.mean"]) == 10
    # 13 + the two walking-threshold shares (S5.3) + the above-the-25-city-median
    # share (S5.2) + the below-the-median share (G1).
    # ... + the green space destination's regional share (LPUGS).
    # ... + the population-weighted heat figures (15).
    # ... + the share of people with a heat index.
    # ... - the nine heat inputs' regional figures (map layers now).
    # ... + the share of people with all daily needs.
    assert len(inventory["relational_rollup.weighted_mean"]) == 32
    # ... plus the four columns of legacy's population grid (S3.6): area, population,
    # intersection count and intersection density. -2 (ratios): ``population_per_sqkm`` and
    # ``grid_intersections_per_sqkm`` are composite ratios of stored results now
    # (``city_profile.RATIOS``), not direct grid kernels.
    # ... + the green space destination's grid access and the grid green cover (2).
    # ... + the six food & drink categories' grid access (6).
    # ... + the 10 heat inputs and the 3 sub-indices, which read observations.
    # ... - the nine heat inputs that are map layers now (the temperature step stays).
    assert len(inventory["kernel.direct.grid_cell"]) == 26
    assert "grid_sample_point_count" in inventory["relational_feature.count"]


def test_comparison_requires_results_and_quantitative_improvement() -> None:
    baseline = _report()
    candidate = deepcopy(baseline)
    candidate["summary"] = {
        "median_wall_seconds": 19.0,
        "p95_wall_seconds": 4.0,
        "median_incremental_peak_rss_bytes": 1_900,
        "median_fingerprint_inputs_seconds": 0.2,
    }
    assert compare_reports(baseline, candidate) == []

    candidate["canonical_results"][0][2] = 2.0
    failures = compare_reports(baseline, candidate)
    assert any("canonical numeric value differs" in failure for failure in failures)


def test_comparison_rejects_fast_candidate_without_required_memory_gain() -> None:
    baseline = _report()
    candidate = deepcopy(baseline)
    candidate["summary"] = {
        "median_wall_seconds": 10.0,
        "p95_wall_seconds": 4.0,
        "median_incremental_peak_rss_bytes": 3_000,
        "median_fingerprint_inputs_seconds": 0.1,
    }
    failures = compare_reports(
        baseline,
        candidate,
        thresholds=ComparisonThresholds(max_incremental_rss_bytes=10_000),
    )
    assert any("memory improvement gate failed" in failure for failure in failures)


def test_weighted_rollup_uses_tight_already_fast_class_budgets() -> None:
    baseline = _report()
    baseline["indicator_slug"] = "pop_walkability"
    baseline["execution_class"] = "relational_rollup.weighted_mean"
    baseline["summary"].update(
        median_wall_seconds=0.065,
        p95_wall_seconds=0.067,
        median_incremental_peak_rss_bytes=45_000_000,
        median_fingerprint_inputs_seconds=0.00003,
    )
    candidate = deepcopy(baseline)
    candidate["summary"].update(
        median_wall_seconds=0.049,
        p95_wall_seconds=0.051,
        median_incremental_peak_rss_bytes=35_000_000,
    )
    assert compare_reports(baseline, candidate) == []

    candidate["summary"]["median_wall_seconds"] = 0.060
    assert any(
        "wall-time improvement gate failed" in failure
        for failure in compare_reports(baseline, candidate)
    )


def test_regression_mode_certifies_an_unchanged_commit() -> None:
    """The gate CI needs, and the one the improvement gate cannot be.

    ``improvement`` demands the class speedup, so comparing a commit with itself
    fails it — correct for "did this optimization deliver?", and useless for
    "did anything rot?". Without a mode that passes on parity there is no gate
    to put in CI at all.
    """
    report = _report()
    assert compare_reports(report, deepcopy(report), mode="regression") == []
    # Same inputs, other question: still expected to fail.
    assert compare_reports(report, deepcopy(report), mode="improvement") != []


def test_an_edition_cannot_certify_against_the_other_editions_baseline() -> None:
    """ADR 0007 invariant 5: each edition carries its OWN certification. A
    Postgres candidate compared against a DuckDB baseline (or vice versa) must
    be refused outright — the editions have different cost models, and a
    cross-edition ratio would gate one edition on the other's clock."""
    baseline = _report()
    baseline["backend"] = "duckdb"
    candidate = deepcopy(baseline)
    candidate["backend"] = "postgres"
    failures = compare_reports(baseline, candidate, mode="regression")
    assert any("backend mismatch" in f for f in failures)


def test_regression_mode_rejects_a_material_slowdown() -> None:
    """A 30% slowdown fails; noise-level drift does not."""
    baseline = _report()
    slower = deepcopy(baseline)
    slower["summary"]["median_wall_seconds"] = (
        baseline["summary"]["median_wall_seconds"] * 1.30
    )
    failures = compare_reports(baseline, slower, mode="regression")
    assert any("wall-time regression gate failed" in f for f in failures), failures

    within_budget = deepcopy(baseline)
    within_budget["summary"]["median_wall_seconds"] = (
        baseline["summary"]["median_wall_seconds"] * 1.05
    )
    assert compare_reports(baseline, within_budget, mode="regression") == []


def test_regression_mode_still_rejects_a_wrong_answer() -> None:
    """Correctness is not traded for speed in either mode.

    A candidate that is fast and wrong must never certify — the whole point of
    checking rows, flags and structure before the clock.
    """
    baseline = _report()
    wrong = deepcopy(baseline)
    wrong["result_rows"] = int(baseline["result_rows"]) - 1
    wrong["summary"]["median_wall_seconds"] = 0.0001
    failures = compare_reports(baseline, wrong, mode="regression")
    assert "result row count differs" in failures, failures


def test_regression_mode_ignores_a_budget_the_baseline_already_broke() -> None:
    """A pre-existing breach is not this commit's regression.

    The absolute budgets are deployment limits. If the baseline already exceeds
    one, every subsequent commit would fail the gate for something none of them
    caused — and a permanently red gate gets switched off, taking the real
    signal with it. The ratio budgets still catch drift.
    """
    baseline = _report()  # deliberately over every absolute budget
    assert float(baseline["summary"]["p95_wall_seconds"]) > 5.0
    assert compare_reports(baseline, deepcopy(baseline), mode="regression") == []


def test_regression_mode_catches_newly_crossing_a_budget() -> None:
    """Crossing the line for the first time IS this commit's regression."""
    baseline = _report()
    baseline["summary"]["p95_wall_seconds"] = 1.0
    baseline["summary"]["median_wall_seconds"] = 1.0
    baseline["summary"]["median_fingerprint_inputs_seconds"] = 0.01
    candidate = deepcopy(baseline)
    # Within the 15% ratio budget, but over the 5 s absolute deployment limit.
    candidate["summary"]["p95_wall_seconds"] = 5.5
    failures = compare_reports(baseline, candidate, mode="regression")
    assert "candidate p95 wall time exceeds absolute budget" in failures, failures
