"""Re-stamp publications built before the phase fingerprints followed node
identities.

``compute_fingerprints`` used to hash hand-picked config sections; it now hashes
what each phase's nodes are asked to build. Every stored fingerprint was computed
the old way, so without this each project would read as out of date after the
deploy and every next run would plan all its phases (cheaply, since the runtime
keys reuse what is unchanged, but needlessly, and saying "settings changed").

A publication is re-stamped only where the old formula, over the snapshot it was
built from, still reproduces the digest it stored: then the new formula over the
same snapshot is that build's digest too, in the new encoding. Nothing is
recomputed from the draft, so a stored fingerprint still names what was built,
which is the rule that keeps it from ever being recomputed otherwise. A
publication the old formula does not reproduce (a snapshot that no longer parses,
a revision the old code had not reached) keeps its digest and reads as out of
date, the safe direction: the next run decides by its reuse keys.

Idempotent: once re-stamped, the old formula no longer matches. Runs at every
start (``api.lifespan``), so a phase planned under the old formula and published
after the deploy is re-stamped by the next one.
"""

from __future__ import annotations

from typing import Any

from ghsci.settings import ProjectConfig
from ghsci.settings.draft import project_config_from_stored_json
from ghsci.storage.ids import ConfigSnapshotId
from ghsci.workflow.freshness import fingerprint_for


def restamp_legacy_fingerprints(control: Any) -> int:
    """Re-stamp every current publication the old formula reproduces; returns
    how many. ``control`` is the workflow control plane."""
    from ghsci.api.analysis_state import compute_fingerprints, legacy_fingerprints

    configs: dict[str, ProjectConfig | None] = {}
    restamped = 0
    for state in control.phase_output.list_all_current():
        config = _built_config(control, state.current_output_id, configs)
        if config is None:
            continue
        # With the population revisions first, then without: a build from before
        # a revision stored the digest without it, and must keep reading as
        # "the population data was updated", not as a settings change.
        for revisions in (True, False):
            old = legacy_fingerprints(config, population_revisions=revisions)
            if fingerprint_for(old, state.phase_key) != state.input_fingerprint:
                continue
            replacement = fingerprint_for(
                compute_fingerprints(config, population_revisions=revisions),
                state.phase_key,
            )
            if (
                replacement is not None
                and control.phase_output.restamp_input_fingerprint(
                    state.project_id,
                    state.scenario_key,
                    state.phase_key,
                    stored=state.input_fingerprint,
                    replacement=replacement,
                )
            ):
                restamped += 1
            break
    return restamped


def _built_config(
    control: Any, output_id: str, configs: dict[str, ProjectConfig | None]
) -> ProjectConfig | None:
    """The config snapshot a publication was built from, or ``None`` when the
    chain to it is broken or it no longer parses."""
    output = control.phase_output.get_output(output_id)
    phase = control.workflow.get_phase(output.phase_run_id) if output else None
    workflow = control.workflow.get_workflow(phase.workflow_run_id) if phase else None
    snapshot_id = workflow.config_snapshot_id if workflow else None
    if snapshot_id is None:
        return None
    if snapshot_id not in configs:
        try:
            snapshot = control.project_config.get_snapshot(
                ConfigSnapshotId(snapshot_id)
            )
            configs[snapshot_id] = project_config_from_stored_json(snapshot.config_json)
        except Exception:  # noqa: BLE001 - an unreadable snapshot keeps its digest
            configs[snapshot_id] = None
    return configs[snapshot_id]


__all__ = ["restamp_legacy_fingerprints"]
