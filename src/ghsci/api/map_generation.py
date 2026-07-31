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

Previously this identity was assembled in one module, string-surgered apart in a
second, and re-parsed by regex in a third — and the dynamic tile route accepted
any ``v`` whatsoever, stamping a year of immutability on it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from ghsci.api.analysis_state import AnalysisStateService
from ghsci.api.layers_service import manifest_schema_version
from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import ProjectId, RunId
from ghsci.storage.interfaces.backend import GlobalBackend

_VERSION_RE = re.compile(
    r"(?P<config_hash>[0-9a-f]{64}):"
    r"(?P<run_id>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"\.(?P<schema_version>[0-9a-f]{12})"
)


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


def resolve_current_map_generation(
    backend: GlobalBackend, project_id: ProjectId
) -> MapGeneration | None:
    """The generation the project's live map is built from, or ``None`` when it
    has never been built. Reads the global DB only — never opens (or waits on)
    the per-project database. Indicator/report runs never count as builds."""
    succeeded = AnalysisStateService(backend).latest_current_ingestion(
        project_id, fingerprint=None
    )
    if succeeded is None:
        return None
    snapshot = backend.project_config.get_snapshot(succeeded.config_snapshot_id)
    return MapGeneration(
        config_hash=str(snapshot.config_hash),
        apply_run_id=UUID(str(succeeded.id)),
        schema_version=manifest_schema_version(),
    )


def generation_was_built(
    backend: GlobalBackend, project_id: ProjectId, generation: MapGeneration
) -> bool:
    """Whether this project ever ran the apply the generation names.

    Separates *superseded* (410 — it existed, the dynamic path can no longer
    reproduce it) from *fiction* (404). Only the run identity is checked: a
    well-formed version pairing a real run with the wrong config hash is not a
    generation this project ever published.
    """
    try:
        row = backend.run.get(RunId(generation.apply_run_id))
    except NotFoundError:
        return False
    return row.project_id == project_id


__all__ = [
    "MapGeneration",
    "generation_was_built",
    "resolve_current_map_generation",
]
