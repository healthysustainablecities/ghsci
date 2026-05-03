"""Tier 2 canary — proves the kernel-only unit-test harness is functional.

Real Tier 2 tests (per `15_TESTING.md` "Tier 2: Kernel unit tests")
fabricate typed `Inputs` and assert kernel return values without DB
access. Kernels ship in M5 onward; this canary verifies harness wiring.
"""

import pytest


@pytest.mark.unit
def test_unit_tier_harness_works() -> None:
    """Trivial pass — proves Tier 2 harness wiring is correct."""
    assert True


@pytest.mark.unit
def test_factories_raise_not_implemented_in_m0() -> None:
    """In M0 every factory raises NotImplementedError with a milestone
    hint. M1+ replaces stubs with real implementations."""
    from ghsci.testing import make_feature

    with pytest.raises(NotImplementedError, match="ships in M3"):
        make_feature(feature_type="region", n=1)


@pytest.mark.unit
def test_pydantic_strict_mode_available() -> None:
    """Pydantic v2 is the IDL per `08_INDICATOR_AUTHORING.md`. Sanity-
    check that strict-mode `extra="forbid"` actually rejects unknowns."""
    from pydantic import BaseModel, ConfigDict, ValidationError

    class StrictModel(BaseModel):
        model_config = ConfigDict(extra="forbid")

        name: str

    with pytest.raises(ValidationError):
        StrictModel(name="ok", unexpected="bad")
