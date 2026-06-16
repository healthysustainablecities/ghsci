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
