"""Assembling the freshness view a workflow request is planned against.

Joins what lives in different places on purpose:

* **what was published** — ``project_phase_state``, written once at publication
  and never rewritten (but for a change of how the digest is encoded,
  ``api.fingerprint_backfill``, which never changes what it names);
* **what is wanted now** — the fingerprint of the current draft configuration;
* **what still stands** — the files a phase recorded with its publication
  (``artifact_files``). One that is gone makes it out of date. The project's database
  is not read: a worker may hold it, and this is asked on every poll.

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

from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

from ghsci.launch.fingerprints import AnalysisFingerprints
from ghsci.storage.ids import ProjectId
from ghsci.storage.interfaces.workflow import (
    Freshness,
    PhaseOutputRepository,
    PhaseOutputRow,
    ProjectPhaseStateRow,
)
from ghsci.storage.project_lifecycle import ProjectLifecycle
from ghsci.workflow.registry import PhaseRegistry
from ghsci.workflow.scope import PhaseState, derive_freshness

# Which fingerprint each phase is judged against.
_FINGERPRINT_FIELD: dict[str, str] = {
    "data_preparation": "map_layers",
    "indicator_computation": "indicators",
    "report_generation": "reports",
}

# The phases whose output is also files: the input layers and the results on the
# grid (ADR 0028).
WRITES_FILES = frozenset({"data_preparation", "indicator_computation"})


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


def artifact_files(files: Iterable[Path], artifacts_dir: Path) -> dict[str, Any]:
    """The artifact manifest of an output whose values are in ``files``."""
    return {"files": sorted(str(file.relative_to(artifacts_dir)) for file in files)}


def _stands(output: PhaseOutputRow | None, artifacts_dir: Path) -> bool:
    """Whether every file ``output`` recorded is still there. One that recorded none
    wrote no layer; one with no record is from before the layers were files, and
    its values are gone."""
    manifest = (output.artifact_manifest_json if output else None) or {}
    files = manifest.get("files")
    return files is not None and all((artifacts_dir / f).is_file() for f in files)


def phase_states(
    *,
    registry: PhaseRegistry,
    outputs: PhaseOutputRepository,
    project_id: str,
    scenario_key: str,
    desired: AnalysisFingerprints,
    lifecycle: ProjectLifecycle | None,
) -> dict[str, PhaseState]:
    """Build the per-phase state ``derive_freshness`` consumes.

    ``lifecycle`` locates the project's files; ``None``, for a backend built without
    a deployment, leaves them unchecked.

    A phase with no stored state yields one anyway, carrying only its desired
    fingerprint: "never published" is an answer, and omitting the entry would
    make it indistinguishable from a phase the registry does not know about.
    """

    stored = {
        state.phase_key: state
        for state in outputs.list_current(project_id, scenario_key)
    }

    wanted = desired_fingerprints(registry=registry, desired=desired)

    def gone(current: ProjectPhaseStateRow) -> bool:
        if current.phase_key not in WRITES_FILES or lifecycle is None:
            return False
        return not _stands(
            outputs.get_output(current.current_output_id),
            lifecycle.artifacts_dir(ProjectId(UUID(project_id))),
        )

    states: dict[str, PhaseState] = {}
    for phase in registry.phases:
        current = stored.get(phase.key)
        states[phase.key] = PhaseState(
            key=phase.key,
            available=phase.available,
            stored_fingerprint=current.input_fingerprint if current else None,
            # Deliberately independent of the fingerprint comparison: the config
            # did not change, the generation it was derived from did (an upstream
            # publication), or its own files are gone.
            invalidated=current is not None
            and (current.stale_since is not None or gone(current)),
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
    lifecycle: ProjectLifecycle | None,
) -> dict[str, Freshness]:
    """Each phase's freshness against ``desired``: the stored publications read
    by :func:`phase_states`, judged by ``derive_freshness``. The one answer for the
    state routes and for the creation of a run."""
    return derive_freshness(
        registry,
        phase_states(
            registry=registry,
            outputs=outputs,
            project_id=project_id,
            scenario_key=scenario_key,
            desired=desired,
            lifecycle=lifecycle,
        ),
    )


__all__ = [
    "artifact_files",
    "current_freshness",
    "desired_fingerprints",
    "fingerprint_for",
    "phase_states",
]
