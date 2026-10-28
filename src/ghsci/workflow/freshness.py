"""Assembling the freshness view a workflow request is planned against.

Joins two halves that live in different places on purpose:

* **what was published** — ``project_phase_state``, written once at publication
  and never rewritten (but for a change of how the digest is encoded,
  ``api.fingerprint_backfill``, which never changes what it names);
* **what is wanted now** — the fingerprint of the current draft configuration.

Freshness is the comparison, computed on read (ADR 0003 §11). The defect this
replaces stored neither: it re-derived a *historical* run's fingerprint from its
config snapshot using whatever code happened to be reading, so editing the
fingerprint function silently re-labelled every past run.

The map from phase key to fingerprint is explicit rather than clever. Each phase
answers to its own nodes' settings identities (``compute_fingerprints``): data
preparation to its loaders' params, indicator computation to its indicators'
effective params, the report to its own settings. None hashes another's; a change
upstream reaches a phase as its upstream's new output.
"""

from __future__ import annotations

from ghsci.launch.fingerprints import AnalysisFingerprints
from ghsci.storage.interfaces.workflow import Freshness, PhaseOutputRepository
from ghsci.workflow.registry import PhaseRegistry
from ghsci.workflow.scope import PhaseState, derive_freshness

# Which fingerprint each phase is judged against.
_FINGERPRINT_FIELD: dict[str, str] = {
    "data_preparation": "map_layers",
    "indicator_computation": "indicators",
    "report_generation": "reports",
}


def fingerprint_for(desired: AnalysisFingerprints, phase_key: str) -> str | None:
    """The fingerprint ``phase_key`` is judged against; ``None`` for a phase
    that is judged against none."""
    field = _FINGERPRINT_FIELD.get(phase_key)
    return getattr(desired, field) if field is not None else None


def desired_fingerprints(
    *, registry: PhaseRegistry, desired: AnalysisFingerprints
) -> dict[str, str | None]:
    """What each phase's input fingerprint *should* be right now.

    Read twice from one place: freshness compares it against what was
    published, and creation stamps it onto the phase rows so publication has
    something to record. Deriving it separately in the two callers is how a
    phase ends up judged against one fingerprint and publishing another.
    """

    return {phase.key: fingerprint_for(desired, phase.key) for phase in registry.phases}


def phase_states(
    *,
    registry: PhaseRegistry,
    outputs: PhaseOutputRepository,
    project_id: str,
    scenario_key: str,
    desired: AnalysisFingerprints,
) -> dict[str, PhaseState]:
    """Build the per-phase state ``derive_freshness`` consumes.

    A phase with no stored state yields one anyway, carrying only its desired
    fingerprint: "never published" is an answer, and omitting the entry would
    make it indistinguishable from a phase the registry does not know about.
    """

    stored = {
        state.phase_key: state
        for state in outputs.list_current(project_id, scenario_key)
    }

    wanted = desired_fingerprints(registry=registry, desired=desired)

    states: dict[str, PhaseState] = {}
    for phase in registry.phases:
        current = stored.get(phase.key)
        states[phase.key] = PhaseState(
            key=phase.key,
            available=phase.available,
            stored_fingerprint=current.input_fingerprint if current else None,
            # Set by an upstream publication, and deliberately independent of
            # the fingerprint comparison: the config did not change, the
            # generation it was derived from did.
            invalidated=bool(current and current.stale_since is not None),
            desired_fingerprint=wanted[phase.key],
        )
    return states


def current_freshness(
    *,
    registry: PhaseRegistry,
    outputs: PhaseOutputRepository,
    project_id: str,
    scenario_key: str,
    desired: AnalysisFingerprints,
) -> dict[str, Freshness]:
    """Each phase's freshness against ``desired``: the stored publications read
    by :func:`phase_states`, judged by ``derive_freshness``."""
    return derive_freshness(
        registry,
        phase_states(
            registry=registry,
            outputs=outputs,
            project_id=project_id,
            scenario_key=scenario_key,
            desired=desired,
        ),
    )


__all__ = [
    "current_freshness",
    "desired_fingerprints",
    "fingerprint_for",
    "phase_states",
]
