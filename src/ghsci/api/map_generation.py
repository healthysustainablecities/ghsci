"""One identity for one built map generation.

A tile URL carrying ``?v=<generation>`` that comes back with a one-year
``immutable`` cache header is a promise: *these bytes belong to that generation,
for ever*. Keeping the promise needs one place that knows which generation is
current and can classify a requested one as current, superseded, or fiction —
**before** an immutable response is minted.

The identity has three parts, and all three matter:

- ``config_hash`` — the project configuration the map was built from;
- ``apply_run_id`` — *which* successful apply produced it. The config hash alone
  is insufficient: ``Refresh sources`` rebuilds from different upstream bytes
  under unchanged configuration. This is also the on-disk artifact directory key
  (``tiles/<apply_run_id>/``);
- ``schema_version`` — the manifest STRUCTURE fingerprint, so a manifest-shape
  change invalidates cached rows even when the data is untouched.

One thing a generation does NOT contain: which revision of each tile archive
it serves. An archive carries its own identity — the revision in its file name
and ``?r=`` — read from disk, never from here. A cache keyed by this identity
alone cannot see a republish; ``tile_coverage_matches`` is the check that can.

Previously this identity was assembled in one module, string-surgered apart in a
second, and re-parsed by regex in a third — and the dynamic tile route accepted
any ``v`` whatsoever, stamping a year of immutability on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from ghsci.api.layers_service import manifest_schema_version
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.project_config import ConfigSnapshot
from ghsci.storage.interfaces.workflow import PhaseRunRow
from ghsci.storage.sqlite.backend import SqliteControlPlane
from ghsci.workflow.publication import CurrentPublication, current_publication

_VERSION_RE = re.compile(
    r"(?P<config_hash>[0-9a-f]{64}):"
    r"(?P<run_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"\.(?P<schema_version>[0-9a-f]{12})"
)

_ENDED = ("succeeded", "failed", "cancelled")


@dataclass(frozen=True)
class MapGeneration:
    """The immutable identity of one built map generation."""

    config_hash: str
    apply_run_id: UUID
    schema_version: str

    @property
    def version(self) -> str:
        """The opaque token clients echo back as ``?v=``."""
        return f"{self.config_hash}:{self.apply_run_id}.{self.schema_version}"

    @property
    def data_generation(self) -> str:
        """The serving-artifact directory key — ``tiles/<data_generation>/``."""
        return str(self.apply_run_id)

    @classmethod
    def parse(cls, raw: str) -> MapGeneration | None:
        """Parse a client-supplied ``v``. ``None`` when it isn't even well-formed
        (so the caller answers 404 without touching any database)."""
        match = _VERSION_RE.fullmatch(raw)
        if match is None:
            return None
        return cls(
            config_hash=match["config_hash"],
            apply_run_id=UUID(match["run_id"]),
            schema_version=match["schema_version"],
        )


def published_snapshot(
    plane: SqliteControlPlane, project_id: Any, phase_key: str = "data_preparation"
) -> tuple[CurrentPublication, ConfigSnapshot] | None:
    """The phase's current publication and the snapshot its workflow
    pinned, or ``None`` before one is published (or when that snapshot is gone).
    Reads the control plane only."""
    published = current_publication(
        plane.phase_output, plane.workflow, str(project_id), phase_key
    )
    if published is None or published.workflow.config_snapshot_id is None:
        return None
    try:
        snapshot = plane.project_config.get_snapshot(
            ConfigSnapshotId(UUID(published.workflow.config_snapshot_id))
        )
    except NotFoundError:
        return None
    return published, snapshot


def resolve_current_map_generation(
    plane: SqliteControlPlane, project_id: ProjectId
) -> MapGeneration | None:
    """The generation the project's live map is built from, or ``None`` when it
    has never been built. Read from the workflow publication chain: current
    data-preparation output -> its phase -> its workflow's pinned snapshot.
    The phase run id IS the artifact directory key (``tiles/<phase_run_id>/``)
    on the workflow path. Never opens (or waits on) the per-project database.
    """
    found = published_snapshot(plane, project_id)
    if found is None:
        return None
    published, snapshot = found
    return MapGeneration(
        config_hash=str(snapshot.config_hash),
        apply_run_id=UUID(published.output.phase_run_id),
        schema_version=manifest_schema_version(),
    )


def unsettled_preparation(
    plane: SqliteControlPlane, project_id: ProjectId, current: MapGeneration | None
) -> PhaseRunRow | None:
    """The data preparation of the active workflow that has begun and is not the
    published one: the tables may hold its rows under ``current``'s version.

    Wider than "in flight" on purpose. A phase that ended is neither published nor
    disowned (``partial_apply``) until the engine gets to it, seconds later."""
    workflow = plane.workflow.find_active_workflow(str(project_id), "")
    if workflow is None:
        return None
    return next(
        (
            phase
            for phase in plane.workflow.list_phases(workflow.id)
            if phase.phase_key == "data_preparation"
            and (
                phase.status in ("running", "cancelling", *_ENDED)
                # Interrupted by a restart and waiting to resume.
                or (phase.status == "ready" and phase.started_at is not None)
            )
            and (current is None or phase.id != str(current.apply_run_id))
        ),
        None,
    )


def generation_was_built(
    plane: SqliteControlPlane, project_id: ProjectId, generation: MapGeneration
) -> bool:
    """Whether this project ever ran the phase the generation names.

    Separates *superseded* (410 — it existed, the dynamic path can no longer
    reproduce it) from *fiction* (404). Only the run identity is checked: a
    well-formed version pairing a real phase with the wrong config hash is not
    a generation this project ever published.
    """
    phase = plane.workflow.get_phase(str(generation.apply_run_id))
    if phase is None:
        return False
    workflow = plane.workflow.get_workflow(phase.workflow_run_id)
    return workflow is not None and workflow.project_id == str(project_id)


__all__ = [
    "MapGeneration",
    "generation_was_built",
    "published_snapshot",
    "resolve_current_map_generation",
    "unsettled_preparation",
]
