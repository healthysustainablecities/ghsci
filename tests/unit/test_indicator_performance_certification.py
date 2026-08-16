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
    assert len(inventory["relational_rollup.mean"]) == 13
    assert len(inventory["relational_rollup.weighted_mean"]) == 13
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
