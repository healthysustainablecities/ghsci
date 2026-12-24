"""``ProjectAnchor`` — the row an edition's data tables hang off.

The control plane owns projects. An edition whose data tables reference a
``projects`` row (foreign keys, per-project partitions, row-level security)
keeps that row here as an anchor, written from the plane's record. An edition
whose data lives in the project's own file has nothing to anchor.
"""

from __future__ import annotations

from typing import Protocol

from ghsci.storage.interfaces.project_config import ProjectRecord


class ProjectAnchor(Protocol):
    def ensure(self, record: ProjectRecord) -> None:
        """Idempotent: make the anchor exist and match the record's owner.
        Callable before the project's first data row. Raises
        ``SharedTablesBusyError`` when another project's write outlasts the wait."""
        ...
