"""DuckDB ``ProjectAnchor`` — nothing to anchor: data lives in the project file."""

from __future__ import annotations

from ghsci.storage.interfaces.project_config import ProjectRecord


class DuckdbProjectAnchor:
    def ensure(self, record: ProjectRecord) -> None:
        del record
