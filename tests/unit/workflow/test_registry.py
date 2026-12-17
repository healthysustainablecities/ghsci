"""Tier 2 — the phase registry.

Acceptance 27 of ADR 0003 is "adding a new phase requires no scheduler
changes", which is only true if the scheduler can get the phase graph, the
invalidation closure and the prerequisite set from here. Those three are what
this pins, along with the validation that lets the scheduler assume a
well-formed registry instead of defending against one.
"""

from __future__ import annotations

from typing import Any

import pytest

from ghsci.workflow.registry import (
    PhaseDefinition,
    PhaseImplementationUnavailableError,
    PhaseRegistry,
    RegistryError,
    UnknownPhaseError,
    build_default_registry,
)

pytestmark = pytest.mark.unit


def _impl() -> dict[str, Any]:
    """A wired implementation. Identity does not matter, presence does."""
    return {
        "output_validator": lambda **kwargs: None,
    }


def _phase(
    key: str, order: int, *, depends_on: tuple[str, ...] = ()
) -> PhaseDefinition:
    return PhaseDefinition(
        key=key,
        version=1,
        display_name=key,
        display_order=order,
        depends_on=depends_on,
        available=False,
        unavailable_reason="test fixture",
    )


# --- The v1 graph ----------------------------------------------------


def test_default_registry_is_the_three_phase_chain() -> None:
    registry = build_default_registry()
    assert registry.keys() == (
        "data_preparation",
        "indicator_computation",
        "report_generation",
    )


def test_an_unwired_phase_is_unavailable_with_a_reason() -> None:
    """It stays visible, not hidden. The UI shows the reason verbatim."""
    report = build_default_registry().get("report_generation")
    assert report.available is False
    assert "not implemented" in (report.unavailable_reason or "")


def test_wiring_an_implementation_makes_a_phase_available() -> None:
    registry = build_default_registry(data_preparation=_impl())
    assert tuple(p.key for p in registry.phases if p.available) == ("data_preparation",)


# --- Invalidation closure and prerequisites --------------------------


def test_descendants_are_the_invalidation_closure() -> None:
    """Publishing a phase marks exactly these stale (ADR §22): transitive, as
    reports depend on indicators and not on data preparation."""
    registry = build_default_registry()
    assert registry.descendants("data_preparation") == (
        "indicator_computation",
        "report_generation",
    )
    assert registry.descendants("indicator_computation") == ("report_generation",)
    assert registry.descendants("report_generation") == ()


def test_live_and_pinned_descendants_agree() -> None:
    """One closure implementation for both paths.

    ``publish`` falls back to the live registry while the app passes the
    pinned document; if these ever diverged, what a publication marks stale
    would depend on which path published.
    """
    registry = build_default_registry()
    pinned = registry.definition_document()
    for key in registry.keys():
        assert registry.descendants(key) == PhaseRegistry.pinned_descendants(
            pinned, key
        )


def test_prerequisites_are_transitive_and_ordered() -> None:
    registry = build_default_registry()
    assert registry.prerequisites("report_generation") == (
        "data_preparation",
        "indicator_computation",
    )
    assert registry.prerequisites("data_preparation") == ()


def test_unknown_phase_raises() -> None:
    with pytest.raises(UnknownPhaseError):
        build_default_registry().get("nope")


# --- Validation ------------------------------------------------------


def _bare(**fields: Any) -> PhaseDefinition:
    return PhaseDefinition(
        key="a", version=1, display_name="A", display_order=100, **fields
    )


@pytest.mark.parametrize(
    ("phases", "match"),
    [
        ([_phase("a", 100), _phase("a", 200)], "duplicate"),
        ([_phase("a", 100, depends_on=("ghost",))], "unknown phase"),
        ([_phase("a", 300), _phase("b", 100, depends_on=("a",))], "not a DAG"),
        # A cycle needs display_order to rise all the way back to itself, so
        # the ordering rule catches it and there is no separate check.
        (
            [
                _phase("a", 100, depends_on=("b",)),
                _phase("b", 200, depends_on=("a",)),
            ],
            "not a DAG",
        ),
        ([_phase("a", 100), _phase("b", 100, depends_on=("a",))], "not a DAG"),
        ([_bare()], "missing"),
        # The reason is user-facing; an empty one shows a blank row.
        ([_bare(available=False)], "must state a reason"),
    ],
    ids=[
        "duplicate_key",
        "unknown_dependency",
        "before_its_dependency",
        "cycle",
        "equal_order",
        "available_without_callables",
        "unavailable_without_reason",
    ],
)
def test_a_malformed_registry_is_rejected(
    phases: list[PhaseDefinition], match: str
) -> None:
    with pytest.raises(RegistryError, match=match):
        PhaseRegistry.build(phases)


def test_phases_are_ordered_by_display_order_not_input_order() -> None:
    registry = PhaseRegistry.build([_phase("b", 200), _phase("a", 100)])
    assert registry.keys() == ("a", "b")


# --- Pinning and resume (ADR D11) ------------------------------------


def test_the_pinned_document_carries_no_callables() -> None:
    """It has to round-trip through JSON in workflow_definition_json."""
    import json

    document = build_default_registry(data_preparation=_impl()).definition_document()
    assert json.loads(json.dumps(document)) == document


def test_the_definition_hash_is_stable_across_builds() -> None:
    assert build_default_registry().definition_hash() == (
        build_default_registry().definition_hash()
    )


def test_the_definition_hash_changes_when_the_graph_changes() -> None:
    assert (
        build_default_registry().definition_hash()
        != build_default_registry(data_preparation=_impl()).definition_hash()
    )


def test_resume_fails_when_a_pinned_implementation_is_absent() -> None:
    """Startup, not fifteen minutes into the phase.

    A workflow pinned to a version this build cannot supply must stop the
    process from claiming it can resume it.
    """
    registry = build_default_registry(data_preparation=_impl())
    with pytest.raises(PhaseImplementationUnavailableError):
        registry.assert_can_resume(
            {"phases": [{"key": "data_preparation", "version": 99, "available": True}]}
        )


def test_resume_ignores_phases_that_were_pinned_unavailable() -> None:
    """An unavailable phase never executed, so no implementation is needed to
    resume past it."""
    build_default_registry().assert_can_resume(
        {"phases": [{"key": "report_generation", "version": 1, "available": False}]}
    )


def test_a_workflow_pinned_to_the_current_registry_resumes() -> None:
    registry = build_default_registry(data_preparation=_impl())
    registry.assert_can_resume(registry.definition_document())
