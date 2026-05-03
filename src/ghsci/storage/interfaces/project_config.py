"""``ProjectConfigRepository`` port.

The first repository port to ship a real shape (others remain stubs in
``MemoryBackend`` until M2 promotes their interfaces here). Owns the
global ``projects`` and ``project_config_snapshot`` tables.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ghsci.settings import ProjectConfig

SnapshotSource = Literal["web_form", "yaml_import", "api", "cli"]


class ProjectRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    codename: str
    name: str
    created_at: datetime
    owner_id: str | None = None


class ConfigSnapshot(BaseModel):
    """Immutable, reproducible record of one validated ``ProjectConfig``.

    ``config_json`` carries the raw user intent (suitable for re-edit /
    re-export). ``resolved_sources_json`` carries the resolution-time
    expansion of every ``SourceSelection`` against the catalog
    (default_params merged, metadata frozen). Re-applying an old
    snapshot uses the resolved sources so reports cite the metadata
    that was current *at snapshot time*, even if the bundled preset
    catalog has since been revised upstream.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    project_id: UUID
    config_version: int = Field(ge=1)
    config_hash: str
    config_json: str
    resolved_sources_json: str
    source: SnapshotSource
    code_version: str
    created_by: str | None = None
    created_at: datetime


# --- Typed errors (per 03_STORAGE_ABSTRACTION.md "Typed errors") -----


class UnknownProjectError(LookupError):
    code = "project_not_found"


class UnknownSnapshotError(LookupError):
    code = "snapshot_not_found"


class DuplicateSnapshotError(ValueError):
    """Re-issuing the same (project_id, config_hash) returns the prior row."""

    code = "snapshot_duplicate"

    def __init__(self, snapshot: ConfigSnapshot) -> None:
        super().__init__(
            f"snapshot for project {snapshot.project_id} "
            f"with hash {snapshot.config_hash} already exists"
        )
        self.existing = snapshot


# --- Protocol --------------------------------------------------------


class ProjectConfigRepository(Protocol):
    """Save intent + create / fetch immutable snapshots."""

    def save_intent(self, project_id: UUID, config: ProjectConfig) -> ProjectRecord:
        """Upsert the user's current intent for ``project_id``.

        Snapshots are not created here; ``create_snapshot`` is the
        point at which intent is frozen for an apply.
        """

    def create_snapshot(
        self,
        project_id: UUID,
        config: ProjectConfig,
        *,
        source: SnapshotSource,
        code_version: str,
        created_by: str | None = None,
    ) -> ConfigSnapshot:
        """Snapshot ``config`` for reproducible execution.

        Raises ``UnknownProjectError`` if ``project_id`` has no
        registered project. Re-issuing the same config produces the
        same row idempotently (returned, not raised).
        """

    def get_snapshot(self, snapshot_id: UUID) -> ConfigSnapshot:
        """Fetch one snapshot. Raises ``UnknownSnapshotError`` if absent."""

    def list_snapshots(self, project_id: UUID) -> list[ConfigSnapshot]:
        """Newest-first list of snapshots for ``project_id``."""
