"""Assembling the freshness view a workflow request is planned against.

Joins two halves that live in different places on purpose:

* **what was published** — ``project_phase_state``, written once at publication
  and never rewritten;
* **what is wanted now** — the fingerprint of the current draft configuration.

Freshness is the comparison, computed on read (ADR 0003 §11). The defect this
replaces stored neither: it re-derived a *historical* run's fingerprint from its
config snapshot using whatever code happened to be reading, so editing the
fingerprint function silently re-labelled every past run.

The map from phase key to fingerprint is explicit rather than clever. There are
two real phases and they answer to different config subsets — data preparation
to region, sources and grid knobs; indicator computation to those *plus* the
indicator selection — and a scheme that derived one from the other would have to
be undone the first time a phase needed its own.
"""

from __future__ import annotations

from ghsci.api.analysis_state import AnalysisFingerprints
from ghsci.storage.interfaces.workflow import PhaseOutputRepository
from ghsci.workflow.registry import PhaseRegistry
from ghsci.workflow.scope import PhaseState

# Which fingerprint each phase is judged against. Report generation is absent
# because it is unavailable; adding it means giving it a fingerprint, not
# defaulting it to a neighbour's.
_FINGERPRINT_FIELD: dict[str, str] = {
    "data_preparation": "map_layers",
    "indicator_computation": "indicators",
}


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

    states: dict[str, PhaseState] = {}
    for phase in registry.phases:
        current = stored.get(phase.key)
        field = _FINGERPRINT_FIELD.get(phase.key)
        states[phase.key] = PhaseState(
            key=phase.key,
            available=phase.available,
            stored_fingerprint=current.input_fingerprint if current else None,
            # Set by an upstream publication, and deliberately independent of
            # the fingerprint comparison: the config did not change, the
            # generation it was derived from did.
            invalidated=bool(current and current.stale_since is not None),
            desired_fingerprint=getattr(desired, field) if field else None,
        )
    return states


__all__ = ["phase_states"]
