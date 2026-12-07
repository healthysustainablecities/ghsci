"""Durable source selection and freshness records.

This catalog answers a different question from the artifact cache: which
upstream snapshot should a run use? A normal recomputation reuses that pinned
answer without network I/O; an explicit update check resolves upstream again.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from ghsci.domain import SourceUpdateMode
from ghsci.storage.ids import new_row_id
from ghsci.storage.interfaces.cache_catalog import CacheSourceRecord, ProjectSourcePin
from ghsci.storage.sqlite.connection import close_connection, open_connection
from ghsci.storage.sqlite.migrations import CONTROL_MIGRATIONS, MigrationRunner
from ghsci.storage.sqlite.repositories.cache_catalog import (
    SqliteCacheCatalogRepository,
    backfill_osm_pins,
)

T = TypeVar("T")


class SourceCatalog:
    """Persist selected upstream identities independently of payload bytes."""

    def __init__(self, catalog_path: Path) -> None:
        self._connection = open_connection(catalog_path)
        MigrationRunner(self._connection).apply_directory(CONTROL_MIGRATIONS)
        backfill_osm_pins(self._connection)
        self._repo = SqliteCacheCatalogRepository(self._connection)

    def close(self) -> None:
        close_connection(self._connection)

    def resolve(
        self,
        *,
        provider: str,
        source_key: str,
        selector_fingerprint: str,
        mode: SourceUpdateMode,
        resolver: Callable[[], T],
        encode: Callable[[T], tuple[str, str | None, dict[str, Any]]],
        decode: Callable[[CacheSourceRecord], T],
    ) -> T:
        existing = self._repo.get_source(provider, source_key)
        if (
            mode == "use_available"
            and existing is not None
            and existing.selector_fingerprint == selector_fingerprint
        ):
            try:
                return decode(existing)
            except (KeyError, TypeError, ValueError):
                # A partial/old metadata row is repaired by resolving it again.
                pass

        resolved = resolver()
        source_uri, upstream_validator, metadata = encode(resolved)
        now = datetime.now(UTC)
        self._repo.upsert_source(
            CacheSourceRecord(
                id=existing.id if existing is not None else str(new_row_id()),
                provider=provider,
                source_key=source_key,
                source_uri=source_uri,
                selector_fingerprint=selector_fingerprint,
                upstream_validator=upstream_validator,
                checked_at=now,
                metadata=metadata,
                created_at=existing.created_at if existing is not None else now,
                updated_at=now,
            )
        )
        return resolved

    def pin_project_source(
        self,
        *,
        project_id: str,
        loader_role: str,
        provider: str,
        source_key: str,
        identity_sha256: str,
        content_sha256: str | None = None,
        source_part: str = "",
        resolved_json: str | None = None,
    ) -> None:
        self._repo.pin_project_source(
            ProjectSourcePin(
                project_id=project_id,
                loader_role=loader_role,
                source_part=source_part,
                resolved_json=resolved_json,
                provider=provider,
                source_key=source_key,
                identity_sha256=identity_sha256,
                selected_at=datetime.now(UTC),
                content_sha256=content_sha256,
            )
        )

    def list_project_sources(
        self, project_id: str, loader_role: str
    ) -> list[ProjectSourcePin]:
        return self._repo.list_project_sources(project_id, loader_role)

    def list_pins_of_source(
        self, loader_role: str, source_key: str, *, owner_of: str | None = None
    ) -> list[ProjectSourcePin]:
        return self._repo.list_pins_of_source(
            loader_role, source_key, owner_of=owner_of
        )

    def project_owner(self, project_id: str) -> str | None:
        return self._repo.project_owner(project_id)

    def drop_project_source(
        self, project_id: str, loader_role: str, source_part: str
    ) -> None:
        self._repo.drop_project_source(project_id, loader_role, source_part)

    def pinned_content_sha256(
        self, *, provider: str, identity_sha256: str
    ) -> str | None:
        """The raw bytes a project pinned to this identity was prepared from.

        ``None`` when no project has pinned it yet: the snapshot is then only
        selected, and its bytes are whatever the first download brings.
        """
        return self._repo.pinned_content_sha256(provider, identity_sha256)


_source_catalogs: dict[tuple[int, str], SourceCatalog] = {}
_source_catalogs_lock = threading.Lock()


def source_catalog_for(catalog_path: str) -> SourceCatalog:
    """One explicitly-managed catalog connection per process and path."""

    key = (os.getpid(), str(Path(catalog_path).resolve()))
    with _source_catalogs_lock:
        catalog = _source_catalogs.get(key)
        if catalog is None:
            catalog = SourceCatalog(Path(key[1]))
            _source_catalogs[key] = catalog
        return catalog


def close_source_catalogs() -> None:
    pid = os.getpid()
    with _source_catalogs_lock:
        owned = [key for key in _source_catalogs if key[0] == pid]
        catalogs = [_source_catalogs.pop(key) for key in owned]
    for catalog in catalogs:
        catalog.close()


__all__ = ["SourceCatalog", "close_source_catalogs", "source_catalog_for"]
