"""Repository port Protocols (per docs/architecture/03_STORAGE_ABSTRACTION.md).

M2 lands the full set; M1 ships only ``ProjectConfigRepository`` so the
``POST /apply`` snapshot endpoint has a typed surface to call.
"""

from ghsci.storage.interfaces.project_config import (
    ConfigSnapshot,
    DuplicateSnapshotError,
    ProjectConfigRepository,
    ProjectRecord,
    SnapshotSource,
    UnknownProjectError,
    UnknownSnapshotError,
)

__all__ = [
    "ConfigSnapshot",
    "DuplicateSnapshotError",
    "ProjectConfigRepository",
    "ProjectRecord",
    "SnapshotSource",
    "UnknownProjectError",
    "UnknownSnapshotError",
]
