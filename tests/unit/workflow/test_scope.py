"""Tier 2 — freshness derivation and scope selection.

Pure functions, so every combination the engine can meet is reachable here
without a database. The cases that matter are the ones where a plausible
implementation is quietly wrong: a gap in a `required` plan, an unavailable
phase blocking everything after it, or "stale" reported as "current" because
the fingerprint could not be computed.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.workflow.registry import build_default_registry
from ghsci.workflow.scope import (
    PhaseState,
    PrerequisiteStaleError,
    assert_prerequisites_current,
    derive_freshness,
    select_phases,
)

pytestmark = pytest.mark.unit

DATA = "data_preparation"
INDICATORS = "indicator_computation"
REPORTS = "report_generation"


def _impl() -> dict[str, Any]:
    return {
        "planner": lambda **kwargs: None,
        "launcher": lambda **kwargs: None,
        "fingerprint": lambda **kwargs: "fp",
        "output_validator": lambda **kwargs: None,
    }


@pytest.fixture
def registry() -> Any:
    """Data preparation and indicators wired; reports left unwired, so the
    unavailable-phase rules have a phase to apply to."""
    return build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )


def _current(key: str) -> PhaseState:
    return PhaseState(
        key=key, available=True, stored_fingerprint="fp", desired_fingerprint="fp"
    )


def _stale(key: str) -> PhaseState:
    return PhaseState(
        key=key, available=True, stored_fingerprint="old", desired_fingerprint="fp"
    )


def _invalidated(key: str) -> PhaseState:
    return PhaseState(
        key=key,
        available=True,
        stored_fingerprint="fp",
        desired_fingerprint="fp",
        invalidated=True,
    )


# --- Freshness --------------------------------------------------------


def test_a_phase_that_never_published_is_missing(registry: Any) -> None:
    freshness = derive_freshness(registry, {})
    assert freshness[DATA] == "missing"


def test_a_matching_fingerprint_is_current(registry: Any) -> None:
    freshness = derive_freshness(registry, {DATA: _current(DATA)})
    assert freshness[DATA] == "current"


def test_a_changed_fingerprint_is_stale(registry: Any) -> None:
    freshness = derive_freshness(registry, {DATA: _stale(DATA)})
    assert freshness[DATA] == "stale"


def test_an_invalidated_phase_is_stale_even_when_the_fingerprint_matches(
    registry: Any,
) -> None:
    """Upstream regeneration, not a config edit.

    The config did not change, so the fingerprints agree; what changed is the
    generation this output was derived from.
    """
    freshness = derive_freshness(
        registry, {DATA: _current(DATA), INDICATORS: _invalidated(INDICATORS)}
    )
    assert freshness[INDICATORS] == "stale"


def test_an_uncomputable_fingerprint_is_stale_not_current(registry: Any) -> None:
    """An unanswerable question about freshness is not a yes."""
    freshness = derive_freshness(
        registry,
        {
            DATA: PhaseState(
                key=DATA,
                available=True,
                stored_fingerprint="fp",
                desired_fingerprint=None,
            )
        },
    )
    assert freshness[DATA] == "stale"


def test_a_phase_whose_prerequisite_is_not_current_is_blocked(registry: Any) -> None:
    freshness = derive_freshness(registry, {INDICATORS: _current(INDICATORS)})
    assert freshness[DATA] == "missing"
    assert freshness[INDICATORS] == "blocked", "blocked outranks its own currency"


def test_blocked_outranks_missing(registry: Any) -> None:
    """Both mean work is needed; only blocked says running it alone will not do."""
    freshness = derive_freshness(registry, {})
    assert freshness[INDICATORS] == "blocked"


def test_an_unimplemented_phase_is_unavailable(registry: Any) -> None:
    assert derive_freshness(registry, {})[REPORTS] == "unavailable"


def test_an_unavailable_prerequisite_does_not_block_forever(registry: Any) -> None:
    """Reports are unavailable, so nothing after them may be permanently stuck.

    With a real fourth phase this is the difference between "not built yet" and
    "the rest of the product is unreachable".
    """
    extended = build_default_registry(
        data_preparation=_impl(), indicator_computation=_impl()
    )
    freshness = derive_freshness(
        extended, {DATA: _current(DATA), INDICATORS: _current(INDICATORS)}
    )
    assert freshness[REPORTS] == "unavailable"


# --- Prerequisite enforcement ----------------------------------------


def test_prerequisite_check_passes_when_upstream_is_current(registry: Any) -> None:
    freshness = derive_freshness(registry, {DATA: _current(DATA)})
    assert_prerequisites_current(registry, INDICATORS, freshness)


def test_prerequisite_check_names_the_blocking_phase(registry: Any) -> None:
    freshness = derive_freshness(registry, {DATA: _stale(DATA)})
    with pytest.raises(PrerequisiteStaleError) as caught:
        assert_prerequisites_current(registry, INDICATORS, freshness)

    error = caught.value
    assert error.requested_phase == INDICATORS
    assert error.blocking_phase == DATA
    # What a broader request would have to start from — the server explains it
    # rather than silently widening the one it was given.
    assert error.recommended_start_phase == DATA


def test_an_unavailable_prerequisite_is_not_a_blocker(registry: Any) -> None:
    freshness = derive_freshness(
        registry, {DATA: _current(DATA), INDICATORS: _current(INDICATORS)}
    )
    assert_prerequisites_current(registry, REPORTS, freshness)


# --- scope = required -------------------------------------------------


def test_required_runs_nothing_when_everything_is_current(registry: Any) -> None:
    freshness = derive_freshness(
        registry, {DATA: _current(DATA), INDICATORS: _current(INDICATORS)}
    )
    assert (
        select_phases(
            registry, scope="required", target_phase=INDICATORS, freshness=freshness
        )
        == ()
    )


def test_required_starts_at_the_earliest_phase_needing_work(registry: Any) -> None:
    freshness = derive_freshness(
        registry, {DATA: _current(DATA), INDICATORS: _stale(INDICATORS)}
    )
    assert select_phases(
        registry, scope="required", target_phase=INDICATORS, freshness=freshness
    ) == (INDICATORS,)


def test_required_from_a_stale_data_phase_includes_indicators(registry: Any) -> None:
    """Contiguous, not just the non-current ones.

    Running data preparation invalidates indicators anyway, so a plan with a
    gap would leave its own descendants stale the moment it finished.
    """
    freshness = derive_freshness(
        registry, {DATA: _stale(DATA), INDICATORS: _current(INDICATORS)}
    )
    assert select_phases(
        registry, scope="required", target_phase=INDICATORS, freshness=freshness
    ) == (DATA, INDICATORS)


def test_required_with_force_runs_everything_regardless(registry: Any) -> None:
    freshness = derive_freshness(
        registry, {DATA: _current(DATA), INDICATORS: _current(INDICATORS)}
    )
    assert select_phases(
        registry,
        scope="required",
        target_phase=INDICATORS,
        freshness=freshness,
        recompute_policy="always",
    ) == (DATA, INDICATORS)


def test_required_never_selects_an_unavailable_phase(registry: Any) -> None:
    freshness = derive_freshness(registry, {})
    assert REPORTS not in select_phases(
        registry, scope="required", target_phase=REPORTS, freshness=freshness
    )


def test_an_unavailable_target_falls_back_to_the_furthest_available_phase(
    registry: Any,
) -> None:
    """Naming reports explicitly must not produce an empty plan."""
    freshness = derive_freshness(registry, {})
    assert select_phases(
        registry, scope="required", target_phase=REPORTS, freshness=freshness
    ) == (DATA, INDICATORS)


# --- scope = phase_only ----------------------------------------------


def test_phase_only_selects_exactly_one_phase(registry: Any) -> None:
    freshness = derive_freshness(registry, {})
    assert select_phases(
        registry,
        scope="phase_only",
        start_phase=INDICATORS,
        target_phase=INDICATORS,
        freshness=freshness,
    ) == (INDICATORS,)


def test_phase_only_requires_a_start_phase(registry: Any) -> None:
    with pytest.raises(ValueError, match="phase_only requires"):
        select_phases(
            registry, scope="phase_only", target_phase=INDICATORS, freshness={}
        )


# --- scope = through_descendants -------------------------------------


def test_through_descendants_runs_the_phase_and_what_follows(registry: Any) -> None:
    freshness = derive_freshness(registry, {})
    assert select_phases(
        registry,
        scope="through_descendants",
        start_phase=DATA,
        target_phase=INDICATORS,
        freshness=freshness,
    ) == (DATA, INDICATORS)


def test_through_descendants_from_the_last_phase_is_just_that_phase(
    registry: Any,
) -> None:
    freshness = derive_freshness(registry, {})
    assert select_phases(
        registry,
        scope="through_descendants",
        start_phase=INDICATORS,
        target_phase=INDICATORS,
        freshness=freshness,
    ) == (INDICATORS,)


def test_through_descendants_stops_at_the_target(registry: Any) -> None:
    freshness = derive_freshness(registry, {})
    assert select_phases(
        registry,
        scope="through_descendants",
        start_phase=DATA,
        target_phase=DATA,
        freshness=freshness,
    ) == (DATA,)


def test_through_descendants_requires_a_start_phase(registry: Any) -> None:
    with pytest.raises(ValueError, match="through_descendants requires"):
        select_phases(
            registry,
            scope="through_descendants",
            target_phase=INDICATORS,
            freshness={},
        )


def test_an_unknown_target_is_rejected(registry: Any) -> None:
    with pytest.raises(ValueError, match="unknown target phase"):
        select_phases(registry, scope="required", target_phase="nope", freshness={})
