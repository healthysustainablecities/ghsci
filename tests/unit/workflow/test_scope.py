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


def test_freshness_before_anything_published(registry: Any) -> None:
    """Blocked and missing both mean work is needed; only blocked says running
    the phase alone will not do, so it outranks missing."""
    assert derive_freshness(registry, {}) == {
        DATA: "missing",
        INDICATORS: "blocked",
        REPORTS: "unavailable",
    }


@pytest.mark.parametrize(
    ("desired", "expected"),
    [
        ("fp", "current"),
        ("changed", "stale"),
        # An unanswerable question about freshness is not a yes.
        (None, "stale"),
    ],
)
def test_freshness_of_a_phase_with_no_prerequisite(
    registry: Any, desired: str | None, expected: str
) -> None:
    state = PhaseState(
        key=DATA, available=True, stored_fingerprint="fp", desired_fingerprint=desired
    )
    assert derive_freshness(registry, {DATA: state})[DATA] == expected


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


def test_a_phase_whose_prerequisite_is_not_current_is_blocked(registry: Any) -> None:
    freshness = derive_freshness(registry, {INDICATORS: _current(INDICATORS)})
    assert freshness[DATA] == "missing"
    assert freshness[INDICATORS] == "blocked", "blocked outranks its own currency"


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


# --- Plans ------------------------------------------------------------

_ALL_CURRENT = {DATA: _current(DATA), INDICATORS: _current(INDICATORS)}


@pytest.mark.parametrize(
    ("states", "request_", "expected"),
    [
        (_ALL_CURRENT, {"scope": "required", "target_phase": INDICATORS}, ()),
        (
            {DATA: _current(DATA), INDICATORS: _stale(INDICATORS)},
            {"scope": "required", "target_phase": INDICATORS},
            (INDICATORS,),
        ),
        # Contiguous, not just the non-current ones: running data preparation
        # invalidates indicators, so a gap would leave them stale.
        (
            {DATA: _stale(DATA), INDICATORS: _current(INDICATORS)},
            {"scope": "required", "target_phase": INDICATORS},
            (DATA, INDICATORS),
        ),
        (
            _ALL_CURRENT,
            {
                "scope": "required",
                "target_phase": INDICATORS,
                "recompute_policy": "always",
            },
            (DATA, INDICATORS),
        ),
        # An unavailable target means as far as you can get, not an empty plan.
        ({}, {"scope": "required", "target_phase": REPORTS}, (DATA, INDICATORS)),
        (
            {},
            {
                "scope": "phase_only",
                "start_phase": INDICATORS,
                "target_phase": INDICATORS,
            },
            (INDICATORS,),
        ),
        (
            {},
            {
                "scope": "through_descendants",
                "start_phase": DATA,
                "target_phase": INDICATORS,
            },
            (DATA, INDICATORS),
        ),
        (
            {},
            {
                "scope": "through_descendants",
                "start_phase": INDICATORS,
                "target_phase": INDICATORS,
            },
            (INDICATORS,),
        ),
        (
            {},
            {
                "scope": "through_descendants",
                "start_phase": DATA,
                "target_phase": DATA,
            },
            (DATA,),
        ),
    ],
    ids=[
        "required_all_current",
        "required_from_the_stale_phase",
        "required_is_contiguous",
        "required_forced",
        "required_unavailable_target",
        "phase_only",
        "descendants",
        "descendants_from_the_last",
        "descendants_stop_at_the_target",
    ],
)
def test_the_selected_plan(
    registry: Any,
    states: dict[str, PhaseState],
    request_: dict[str, Any],
    expected: tuple[str, ...],
) -> None:
    freshness = derive_freshness(registry, states)
    assert select_phases(registry, freshness=freshness, **request_) == expected


@pytest.mark.parametrize(
    ("request_", "match"),
    [
        ({"scope": "phase_only", "target_phase": INDICATORS}, "phase_only requires"),
        (
            {"scope": "through_descendants", "target_phase": INDICATORS},
            "through_descendants requires",
        ),
        ({"scope": "required", "target_phase": "nope"}, "unknown target phase"),
    ],
)
def test_a_request_that_cannot_be_planned_is_rejected(
    registry: Any, request_: dict[str, Any], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        select_phases(registry, freshness={}, **request_)


# --- scope = through_descendants -------------------------------------
