"""Lease-safe garbage collection and physical retention for shared payloads."""

from __future__ import annotations

import os
import shutil
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from ghsci.storage.interfaces.cache_catalog import (
    CacheArtifactRecord,
    CacheGenerationRecord,
)
from ghsci.storage.sqlite.repositories.cache_catalog import SqliteCacheCatalogRepository

_GC_GRACE = timedelta(hours=24)
_MAINTENANCE_LEASE = timedelta(minutes=5)


@dataclass(frozen=True)
class CacheGarbageCollectionResult:
    generations_removed: int
    orphan_directories_removed: int
    bytes_reclaimed: int


@dataclass(frozen=True)
class CachePruneResult:
    bytes_before: int
    bytes_after: int
    artifacts_removed: int
    garbage: CacheGarbageCollectionResult


def _safe_logical_dir(path: Path, root: Path) -> Path | None:
    """Return a lexical managed path without following a hostile symlink."""

    lexical = path.absolute()
    if not lexical.is_relative_to(root):
        return None
    if lexical.is_symlink():
        return lexical
    try:
        return lexical if lexical.resolve().is_relative_to(root) else None
    except OSError:
        return None


def _filesystem_bytes(path: Path) -> int:
    """Count logical bytes actually present, including manifests and leftovers."""

    try:
        if path.is_symlink() or path.is_file():
            return path.lstat().st_size
        total = path.lstat().st_size if path.exists() else 0
        for parent, directories, files in os.walk(path, followlinks=False):
            base = Path(parent)
            for name in directories:
                candidate = base / name
                if candidate.is_symlink():
                    total += candidate.lstat().st_size
            for name in files:
                total += (base / name).lstat().st_size
        return total
    except OSError:
        return 0


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _looks_managed_orphan(path: Path) -> bool:
    if path.name.startswith(".staging_"):
        return True
    try:
        UUID(path.name)
    except ValueError:
        return False
    return True


def collect_shared_cache_garbage(
    root: Path,
    repository: SqliteCacheCatalogRepository,
    *,
    now: datetime | None = None,
) -> CacheGarbageCollectionResult:
    """Reap retired generations and abandoned staging under known cache keys.

    Every logical artifact is leased before inspection and deletion. The grace
    window protects readers that retained an immutable generation path across a
    pointer swap and protects slow builders after an unclean process exit.
    """

    now = now or datetime.now(UTC)
    cutoff = now - _GC_GRACE
    resolved_root = root.resolve()
    by_artifact: dict[str, list[CacheGenerationRecord]] = defaultdict(list)
    for generation in repository.list_generations():
        by_artifact[generation.artifact_key].append(generation)

    removed_generations = 0
    removed_orphans = 0
    reclaimed = 0
    for artifact_key in by_artifact:
        owner = f"gc:{uuid4()}"
        if not repository.acquire_lease(
            artifact_key,
            owner,
            now=now,
            expires_at=now + _MAINTENANCE_LEASE,
        ):
            continue
        try:
            current = repository.list_generations(artifact_key)
            known = {generation.generation_id for generation in current}
            parents: set[Path] = set()
            for generation in current:
                path = Path(generation.landing_path).absolute()
                parent = _safe_logical_dir(path.parent, resolved_root)
                if parent is None:
                    continue
                parents.add(parent)
                retired_at = generation.retired_at or generation.created_at
                if generation.is_active or retired_at >= cutoff:
                    continue
                size = _filesystem_bytes(path)
                _remove(path)
                if repository.delete_inactive_generation(
                    artifact_key, generation.generation_id
                ):
                    removed_generations += 1
                    reclaimed += size

            for parent in parents:
                if not parent.is_dir() or parent.is_symlink():
                    continue
                for candidate in parent.iterdir():
                    if (
                        not candidate.is_dir()
                        or candidate.name in known
                        or not _looks_managed_orphan(candidate)
                    ):
                        continue
                    try:
                        if (
                            datetime.fromtimestamp(candidate.stat().st_mtime, tz=UTC)
                            >= cutoff
                        ):
                            continue
                        size = _filesystem_bytes(candidate)
                        _remove(candidate)
                        removed_orphans += 1
                        reclaimed += size
                    except OSError:
                        continue
        finally:
            repository.release_lease(artifact_key, owner)

    return CacheGarbageCollectionResult(
        generations_removed=removed_generations,
        orphan_directories_removed=removed_orphans,
        bytes_reclaimed=reclaimed,
    )


def _stored_artifacts(
    repository: SqliteCacheCatalogRepository, resolved_root: Path
) -> Iterator[tuple[CacheArtifactRecord, Path, int]]:
    """Every catalogued artifact under the root, its directory and its size."""
    for artifact in repository.list_artifacts():
        landing = _safe_logical_dir(
            Path(artifact.landing_path).absolute().parent, resolved_root
        )
        if landing is not None:
            yield artifact, landing, _filesystem_bytes(landing)


def _remove_artifact(
    repository: SqliteCacheCatalogRepository,
    artifact: CacheArtifactRecord,
    landing: Path,
    observed_size: int,
    *,
    accessed_before: datetime | None = None,
) -> int | None:
    """Remove one artifact under its lease and return the bytes freed; ``None`` when
    it is leased, was replaced since it was listed, or was used since
    ``accessed_before``. Source selection is provenance, not cached bytes: it stays
    pinned, and a later fetch must revalidate the same identity or fail closed."""

    def in_use(record: CacheArtifactRecord) -> bool:
        return accessed_before is not None and (
            record.last_accessed_at >= accessed_before
        )

    if in_use(artifact):
        return None
    owner = f"retention:{uuid4()}"
    now = datetime.now(UTC)
    if not repository.acquire_lease(
        artifact.artifact_key, owner, now=now, expires_at=now + _MAINTENANCE_LEASE
    ):
        return None
    try:
        current = repository.get_artifact(artifact.artifact_key)
        if (
            current is None
            or current.generation_id != artifact.generation_id
            or in_use(current)
        ):
            return None
        reclaimed = _filesystem_bytes(landing) or observed_size
        _remove(landing)
        repository.delete_artifact(artifact.artifact_key)
        return reclaimed
    finally:
        repository.release_lease(artifact.artifact_key, owner)


def enforce_shared_cache_budget(
    root: Path,
    repository: SqliteCacheCatalogRepository,
    *,
    max_bytes: int,
) -> CachePruneResult:
    """Garbage-collect, then LRU-prune actual managed filesystem bytes."""

    resolved_root = root.resolve()
    garbage = collect_shared_cache_garbage(root, repository)
    # Bytes a project pin names are never budget candidates: the provider
    # replaces its file under the same URL (Geofabrik, daily), so once gone they
    # cannot be fetched again and the project cannot rerun to the same results.
    # The files the results on show were made from are held the same way, by their
    # published record. They become ordinary cache when neither names them
    # (cache_retained_artifacts). They still count toward the total.
    pinned = {
        artifact.artifact_key for artifact in repository.list_retained_artifacts()
    }
    candidates: list[tuple[CacheArtifactRecord, Path, int]] = []
    total = 0
    for artifact, landing, size in _stored_artifacts(repository, resolved_root):
        total += size
        if artifact.artifact_key not in pinned:
            candidates.append((artifact, landing, size))

    before = total
    removed = 0
    for artifact, landing, size in candidates:
        if total <= max_bytes:
            break
        reclaimed = _remove_artifact(repository, artifact, landing, size)
        if reclaimed is not None:
            total = max(0, total - reclaimed)
            removed += 1

    return CachePruneResult(before, total, removed, garbage)


def prune_stale_project_artifacts(
    root: Path,
    repository: SqliteCacheCatalogRepository,
    *,
    accessed_before: datetime,
) -> CachePruneResult:
    """Reap Tier-2 artifacts under one project's root not accessed since a cutoff.

    The per-project analogue of ``enforce_shared_cache_budget``: same lease +
    recheck + remove-landing-parent discipline, but retention is by *liveness*
    (``last_accessed_at``), not bytes. Called after a successful run of the full
    loader chain with ``accessed_before`` = that run's start: every artifact the
    current configuration needs was built or touched during the run (catalog
    hits and manifest rehydration both stamp access), so anything older belongs
    to a configuration this project no longer has. The cost of the trade is
    compute, never data — a pruned artifact rebuilds from Tier-1 sources on the
    next run that wants it.

    ``root`` scopes everything: rows landing outside it (Tier-1 payloads, other
    projects' artifact trees) are never candidates.
    """

    resolved_root = root.resolve()
    garbage = collect_shared_cache_garbage(root, repository)
    candidates: list[tuple[CacheArtifactRecord, Path, int]] = []
    total = 0
    for artifact, landing, size in _stored_artifacts(repository, resolved_root):
        total += size
        candidates.append((artifact, landing, size))

    before = total
    removed = 0
    for artifact, landing, size in candidates:
        reclaimed = _remove_artifact(
            repository, artifact, landing, size, accessed_before=accessed_before
        )
        if reclaimed is not None:
            total = max(0, total - reclaimed)
            removed += 1

    return CachePruneResult(before, total, removed, garbage)


__all__ = [
    "CacheGarbageCollectionResult",
    "CachePruneResult",
    "collect_shared_cache_garbage",
    "enforce_shared_cache_budget",
    "prune_stale_project_artifacts",
]
