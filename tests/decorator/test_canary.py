"""Tier 1 canary — proves the decorator-tier harness is functional.

Real Tier 1 tests (per `15_TESTING.md` "Tier 1: Decorator tests")
exercise `@indicator` / `@source_loader` / `@report` registration plus
catalog sync. Those decorators ship in M5 onward; this canary just
verifies the harness imports and runs.
"""

import pytest


@pytest.mark.decorator
def test_decorator_tier_harness_works() -> None:
    """Trivial pass — proves Tier 1 harness wiring is correct."""
    assert True


@pytest.mark.decorator
def test_factories_module_imports() -> None:
    """The public factory surface imports cleanly even though most
    factories raise NotImplementedError until later milestones."""
    from ghsci.testing import (
        assert_fingerprint_deterministic,
        assert_result_rows,
        assert_value_type_conformance,
        make_feature,
        make_feature_relationship,
        make_indicator_result_set,
        make_observation,
        make_scenario,
    )

    # M0: every factory raises NotImplementedError.
    for fn in (
        make_feature,
        make_observation,
        make_indicator_result_set,
        make_feature_relationship,
        make_scenario,
    ):
        assert callable(fn)
    for fn in (
        assert_result_rows,
        assert_fingerprint_deterministic,
        assert_value_type_conformance,
    ):
        assert callable(fn)
