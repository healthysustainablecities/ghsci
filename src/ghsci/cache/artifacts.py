"""Manifest-validated, leased filesystem artifact cache.

SQLite coordinates builders and records integrity metadata. Payload bytes stay
on the filesystem and are published only after a complete staged build.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from ghsci._abort import raise_if_aborted
from ghsci._hashing import sha256_file
from ghsci.domain import CacheAccessOutcome
from ghsci.storage.interfaces.cache_catalog import (
    CacheArtifactMember,
    CacheArtifactRecord,
)
from ghsci.storage.sqlite.connection import close_connection, open_connection
from ghsci.storage.sqlite.migrations import CONTROL_MIGRATIONS, MigrationRunner
from ghsci.storage.sqlite.repositories.cache_catalog import (
    SqliteCacheCatalogRepository,
)

CACHE_MANIFEST_NAME = ".ghsci-cache-manifest.json"
_LEASE_SECONDS = 90
_HEARTBEAT_SECONDS = 20
_WAIT_TIMEOUT_SECONDS = 7_200
_FULL_VERIFY_INTERVAL = timedelta(days=7)
_ORPHAN_STAGING_AGE = timedelta(hours=24)


@dataclass(frozen=True)
class VerifiedArtifact:
    artifact_key: str
    generation_id: str
    root_path: Path
    members: tuple[CacheArtifactMember, ...]
    outcome: CacheAccessOutcome
    verified_at: datetime | None


def _fsync(path: Path) -> None:
    """Durably flush one file or directory entry before publication."""

    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDONLY)
        os.fsync(descriptor)
    except OSError:
        # Some filesystems do not permit directory fsync. Atomic generation
        # publication remains correct there, but cannot promise power-loss
        # durability beyond the filesystem's own contract.
        return
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _require_whole_geotiff(path: Path) -> None:
    """Raise unless ``path`` holds the blocks its own index lists.

    GDAL writes a GeoTIFF's last blocks and its index when the file closes, and
    rasterio drops the error a full disk gives there. The file left behind does not
    open, ends before one of its blocks, or lists none and reads as an empty raster.
    Only the index is read, never a pixel. A block missing among others is a sparse
    file, which a download may be.
    """
    import rasterio
    from rasterio.errors import RasterioIOError

    try:
        with rasterio.open(path) as src:
            end = max(
                int(src.get_tag_item(f"BLOCK_OFFSET_{x}_{y}", "TIFF", bidx=band) or 0)
                + int(src.get_tag_item(f"BLOCK_SIZE_{x}_{y}", "TIFF", bidx=band) or 0)
                for band in src.indexes
                for (y, x), _ in src.block_windows(band)
            )
    except RasterioIOError as exc:
        raise OSError(
            f"{path.name} does not open as a GeoTIFF (disk full?): {exc}"
        ) from exc
    if not 0 < end <= path.stat().st_size:
        raise OSError(f"{path.name} was cut short while it was written: disk full?")


def stage_members(
    staging: Path, members: Sequence[str], build: Callable[[Path], None]
) -> None:
    """Run ``build`` into ``staging`` and verify every declared member landed whole.

    The one shared step of the two promotion dances (the leased catalog's
    generation publish and the unbound filesystem fallback): a build that did
    not produce exactly its declared members must fail HERE, identically, in
    both — this check drifting between the copies is how a partial artifact
    once became a future cache hit.
    """
    build(staging)
    missing = [name for name in members if not (staging / name).is_file()]
    if missing:
        raise FileNotFoundError(
            f"artifact build did not produce expected member(s) {missing} in {staging}"
        )
    for name in members:
        if name.endswith(".tif"):
            _require_whole_geotiff(staging / name)


def _reap_orphan_staging(parent: Path, *, now: datetime) -> None:
    """Remove only GHSCI-owned staging directories older than a day."""

    if not parent.is_dir():
        return
    cutoff = now.timestamp() - _ORPHAN_STAGING_AGE.total_seconds()
    for candidate in parent.iterdir():
        if not candidate.is_dir() or not candidate.name.startswith(".staging_"):
            continue
        try:
            if candidate.stat().st_mtime < cutoff:
                shutil.rmtree(candidate, ignore_errors=True)
        except OSError:
            continue


class ArtifactCache:
    """One process-local facade over the shared SQLite cache catalog."""

    def __init__(self, catalog_path: Path) -> None:
        self._connection = open_connection(catalog_path)
        MigrationRunner(self._connection).apply_directory(CONTROL_MIGRATIONS)
        self._repo = SqliteCacheCatalogRepository(self._connection)

    def close(self) -> None:
        """Release this process's SQLite handle; idempotent at the registry edge."""

        close_connection(self._connection)

    @property
    def repository(self) -> SqliteCacheCatalogRepository:
        """The underlying catalog repository, for maintenance passes that need
        raw record access (retention, GC) on this process's pooled connection."""

        return self._repo

    def touch_path(self, landing_path: Path) -> bool:
        """Stamp an access for the generation directory at ``landing_path``.

        The rehydration reuse path never calls ``get_or_build`` (it revalidates
        a manifest-recorded file directly), so without this the access-time
        retention would read a live artifact as stale. False when no catalog
        row matches (uncatalogued landing) — harmless by design.
        """

        return self._repo.touch_artifact_at_path(
            str(Path(landing_path).resolve()), now=datetime.now(UTC)
        )

    def get_or_build(
        self,
        landing_dir: Path,
        members: Sequence[str],
        build: Callable[[Path], None],
        *,
        artifact_key: str,
        artifact_kind: str,
        producer: str,
        producer_version: str,
        input_manifest: dict[str, Any] | None = None,
        force: bool = False,
    ) -> VerifiedArtifact:
        """Return a verified artifact, coordinating misses across processes."""

        # Catalog paths are canonical absolute paths so maintenance matching is
        # independent of the API/worker process working directory.
        landing_dir = Path(landing_dir).resolve()
        now = datetime.now(UTC)
        record = self._repo.get_artifact(artifact_key)
        initial_generation = record.generation_id if record is not None else None

        def _satisfies_request(candidate: CacheArtifactRecord) -> bool:
            """Whether ``candidate`` is usable for this invocation.

            A forced caller wants one generation newer than the artifact it
            observed on entry. Comparing against wall-clock request time races
            with publication: another process may stamp ``created_at`` just
            before this process finishes spawning, even though its build is
            still in flight. Comparing generations makes concurrent force
            requests coalesce without letting a pre-existing artifact satisfy
            the request.
            """

            return (
                not force
                or initial_generation is None
                or candidate.generation_id != initial_generation
            )

        if not force and record is not None and record.state == "ready":
            valid, fully_verified = self._validate(record, landing_dir, now=now)
            if valid:
                if fully_verified:
                    self._repo.mark_artifact_verified(artifact_key, now=now)
                else:
                    self._repo.touch_artifact(artifact_key, now=now)
                return self._verified(record, "hit")
            self._repo.mark_artifact_corrupt(artifact_key, now=now)

        owner = f"{os.getpid()}:{uuid4()}"
        deadline = time.monotonic() + _WAIT_TIMEOUT_SECONDS
        while True:
            now = datetime.now(UTC)
            if self._repo.acquire_lease(
                artifact_key,
                owner,
                now=now,
                expires_at=now + timedelta(seconds=_LEASE_SECONDS),
            ):
                break
            record = self._repo.get_artifact(artifact_key)
            if (
                record is not None
                and record.state == "ready"
                and _satisfies_request(record)
            ):
                valid, fully_verified = self._validate(record, landing_dir, now=now)
                if valid:
                    if fully_verified:
                        self._repo.mark_artifact_verified(artifact_key, now=now)
                    else:
                        self._repo.touch_artifact(artifact_key, now=now)
                    return self._verified(record, "hit")
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"timed out waiting for cache artifact {artifact_key}"
                )
            # Waiting on another builder (a prefetch thread, another project's
            # run) is the longest silent wait in a run — up to the deadline
            # above. A cancelled run leaves it now; the builder carries on.
            raise_if_aborted()
            time.sleep(0.15 + random.random() * 0.35)  # noqa: S311 - jitter only

        # A builder could have published between our last read and lease claim.
        try:
            record = self._repo.get_artifact(artifact_key)
            if (
                record is not None
                and record.state == "ready"
                and _satisfies_request(record)
            ):
                verified_at = datetime.now(UTC)
                valid, fully_verified = self._validate(
                    record, landing_dir, now=verified_at
                )
                if valid:
                    if fully_verified:
                        self._repo.mark_artifact_verified(artifact_key, now=verified_at)
                    else:
                        self._repo.touch_artifact(artifact_key, now=verified_at)
                    return self._verified(record, "hit")
            if not force:
                adopted = self._adopt_orphan_generation(
                    landing_dir,
                    members,
                    artifact_key=artifact_key,
                    now=datetime.now(UTC),
                )
                if adopted is not None:
                    return self._verified(adopted, "repaired")
            return self._build_and_publish(
                landing_dir,
                members,
                build,
                artifact_key=artifact_key,
                artifact_kind=artifact_kind,
                producer=producer,
                producer_version=producer_version,
                input_manifest=input_manifest or {},
                owner=owner,
                outcome=("forced" if force else ("repaired" if record else "built")),
            )
        finally:
            self._repo.release_lease(artifact_key, owner)

    def lookup(
        self, landing_dir: Path, *, artifact_key: str
    ) -> VerifiedArtifact | None:
        """The ready artifact for ``artifact_key`` if it verifies, else ``None``.

        The hit half of :meth:`get_or_build` without the miss: no lease, no
        build, no orphan adoption. For a caller that has something better to
        do on a miss than build, such as reusing what was derived from the
        artifact. A failed check marks nothing: repair stays with the next
        ``get_or_build``.
        """

        landing_dir = Path(landing_dir).resolve()
        now = datetime.now(UTC)
        record = self._repo.get_artifact(artifact_key)
        if record is None or record.state != "ready":
            return None
        valid, fully_verified = self._validate(record, landing_dir, now=now)
        if not valid:
            return None
        if fully_verified:
            self._repo.mark_artifact_verified(artifact_key, now=now)
        else:
            self._repo.touch_artifact(artifact_key, now=now)
        return self._verified(record, "hit")

    def member_sha256(self, artifact_key: str, member_name: str) -> str | None:
        record = self._repo.get_artifact(artifact_key)
        if record is None or record.state != "ready":
            return None
        return next(
            (
                member.content_sha256
                for member in record.members
                if member.member_name == member_name
            ),
            None,
        )

    @staticmethod
    def _verified(
        record: CacheArtifactRecord, outcome: CacheAccessOutcome
    ) -> VerifiedArtifact:
        return VerifiedArtifact(
            artifact_key=record.artifact_key,
            generation_id=record.generation_id,
            root_path=Path(record.landing_path),
            members=record.members,
            outcome=outcome,
            verified_at=record.verified_at,
        )

    def _validate(
        self,
        record: CacheArtifactRecord,
        landing_dir: Path,
        *,
        now: datetime,
    ) -> tuple[bool, bool]:
        generation_dir = Path(record.landing_path)
        if generation_dir.parent != landing_dir or not generation_dir.is_dir():
            return False, False
        manifest_path = generation_dir / CACHE_MANIFEST_NAME
        try:
            manifest = json.loads(manifest_path.read_text())
        except (OSError, json.JSONDecodeError):
            return False, False
        if (
            manifest.get("artifact_key") != record.artifact_key
            or manifest.get("generation_id") != record.generation_id
            or manifest.get("artifact_kind") != record.artifact_kind
            or manifest.get("producer") != record.producer
            or manifest.get("producer_version") != record.producer_version
            or manifest.get("input_manifest") != record.input_manifest
        ):
            return False, False
        by_name = {member.member_name: member for member in record.members}
        manifest_members = manifest.get("members", {})
        if set(by_name) != set(manifest_members):
            return False, False
        if any(
            manifest_members[name].get("sha256") != member.content_sha256
            or manifest_members[name].get("size_bytes") != member.size_bytes
            for name, member in by_name.items()
        ):
            return False, False
        full_verify = (
            record.verified_at is None
            or now - record.verified_at >= _FULL_VERIFY_INTERVAL
        )
        for name, member in by_name.items():
            path = generation_dir / name
            try:
                if not path.is_file() or path.stat().st_size != member.size_bytes:
                    return False, False
            except OSError:
                return False, False
            if full_verify and sha256_file(path) != member.content_sha256:
                return False, False
        return True, full_verify

    def _adopt_orphan_generation(
        self,
        landing_dir: Path,
        members: Sequence[str],
        *,
        artifact_key: str,
        now: datetime,
    ) -> CacheArtifactRecord | None:
        """Adopt the newest intact generation dir for this key, if any.

        Recovers Tier-1 payloads whose catalog rows are gone while the bytes
        survived — a recreated control plane (offline clean-start keeps
        ``cache.dir`` payload files but replaces ``global.sqlite``), a
        fail-open ``clear_downloads`` that could not delete an open file, or
        a crash between generation rename and catalog publication. Without
        adoption every such payload is re-downloaded once per reset (observed
        in production: the same Geofabrik extract, byte-identical, fetched
        twice in one evening around a clean-start).

        Adoption is *stricter* than a catalog hit: the generation must carry
        its own ``.ghsci-cache-manifest.json`` naming this ``artifact_key``
        and exactly the requested members, and every member's sha256 is
        recomputed from disk against that manifest before the catalog row is
        written. The manifest is fsynced into staging before the generation
        rename, so an intact manifest implies fully staged bytes; the hash
        check then proves them. Called only under the build lease, so
        adoption cannot race a concurrent builder for the same key.
        """
        if not landing_dir.is_dir():
            return None
        best: CacheArtifactRecord | None = None
        for candidate in sorted(landing_dir.iterdir()):
            if not candidate.is_dir() or candidate.name.startswith("."):
                continue
            try:
                manifest = json.loads((candidate / CACHE_MANIFEST_NAME).read_text())
            except (OSError, json.JSONDecodeError):
                continue
            if (
                manifest.get("artifact_key") != artifact_key
                or manifest.get("generation_id") != candidate.name
            ):
                continue
            manifest_members = manifest.get("members", {})
            if not isinstance(manifest_members, dict) or set(manifest_members) != set(
                members
            ):
                continue
            member_records: list[CacheArtifactMember] = []
            intact = True
            for name in sorted(members):
                expected = manifest_members[name]
                path = candidate / name
                expected_sha = expected.get("sha256")
                expected_size = expected.get("size_bytes")
                try:
                    if (
                        not isinstance(expected_sha, str)
                        or not isinstance(expected_size, int)
                        or not path.is_file()
                        or path.stat().st_size != expected_size
                        or sha256_file(path) != expected_sha
                    ):
                        intact = False
                        break
                except OSError:
                    intact = False
                    break
                member_records.append(
                    CacheArtifactMember(
                        member_name=name,
                        content_sha256=expected_sha,
                        size_bytes=expected_size,
                    )
                )
            if not intact:
                continue
            try:
                created_at = datetime.fromisoformat(str(manifest["created_at"]))
            except (KeyError, ValueError):
                created_at = now
            record = CacheArtifactRecord(
                artifact_key=artifact_key,
                generation_id=candidate.name,
                artifact_kind=str(manifest.get("artifact_kind", "")),
                producer=str(manifest.get("producer", "")),
                producer_version=str(manifest.get("producer_version", "")),
                landing_path=str(candidate),
                input_manifest=(
                    manifest.get("input_manifest")
                    if isinstance(manifest.get("input_manifest"), dict)
                    else {}
                ),
                state="ready",
                size_bytes=sum(member.size_bytes for member in member_records),
                created_at=created_at,
                verified_at=now,
                last_accessed_at=now,
                members=tuple(member_records),
            )
            if best is None or record.created_at > best.created_at:
                best = record
        if best is None:
            return None
        self._repo.publish_artifact(best)
        return best

    def _build_and_publish(
        self,
        landing_dir: Path,
        members: Sequence[str],
        build: Callable[[Path], None],
        *,
        artifact_key: str,
        artifact_kind: str,
        producer: str,
        producer_version: str,
        input_manifest: dict[str, Any],
        owner: str,
        outcome: CacheAccessOutcome,
    ) -> VerifiedArtifact:
        landing_dir.mkdir(parents=True, exist_ok=True)
        _reap_orphan_staging(landing_dir, now=datetime.now(UTC))
        generation_id = str(uuid4())
        staging = landing_dir / f".staging_{generation_id}"
        generation_dir = landing_dir / generation_id
        staging.mkdir(parents=True, exist_ok=False)
        stop = threading.Event()
        lease_lost = threading.Event()

        def _heartbeat() -> None:
            while not stop.wait(_HEARTBEAT_SECONDS):
                now = datetime.now(UTC)
                if not self._repo.heartbeat_lease(
                    artifact_key,
                    owner,
                    now=now,
                    expires_at=now + timedelta(seconds=_LEASE_SECONDS),
                ):
                    lease_lost.set()
                    return

        heartbeat = threading.Thread(target=_heartbeat, daemon=True)
        heartbeat.start()
        try:
            stage_members(staging, members, build)
            member_records = tuple(
                CacheArtifactMember(
                    member_name=name,
                    content_sha256=sha256_file(staging / name),
                    size_bytes=(staging / name).stat().st_size,
                )
                for name in sorted(members)
            )
            created_at = datetime.now(UTC)
            manifest = {
                "schema_version": 1,
                "artifact_key": artifact_key,
                "generation_id": generation_id,
                "artifact_kind": artifact_kind,
                "producer": producer,
                "producer_version": producer_version,
                "input_manifest": input_manifest,
                "created_at": created_at.isoformat(),
                "members": {
                    member.member_name: {
                        "sha256": member.content_sha256,
                        "size_bytes": member.size_bytes,
                    }
                    for member in member_records
                },
            }
            (staging / CACHE_MANIFEST_NAME).write_text(
                json.dumps(manifest, sort_keys=True, separators=(",", ":"))
            )
            for member in member_records:
                _fsync(staging / member.member_name)
            _fsync(staging / CACHE_MANIFEST_NAME)
            _fsync(staging)
            # A builder that lost ownership must never publish. Renew once at
            # the commit boundary to fence an expired/stolen lease; this also
            # gives the rename a fresh 90-second ownership window.
            lease_now = datetime.now(UTC)
            if lease_lost.is_set() or not self._repo.heartbeat_lease(
                artifact_key,
                owner,
                now=lease_now,
                expires_at=lease_now + timedelta(seconds=_LEASE_SECONDS),
            ):
                raise RuntimeError(
                    f"lost cache build lease before publishing {artifact_key}"
                )
            staging.rename(generation_dir)
            _fsync(landing_dir)
            record = CacheArtifactRecord(
                artifact_key=artifact_key,
                generation_id=generation_id,
                artifact_kind=artifact_kind,
                producer=producer,
                producer_version=producer_version,
                landing_path=str(generation_dir),
                input_manifest=input_manifest,
                state="ready",
                size_bytes=sum(member.size_bytes for member in member_records),
                created_at=created_at,
                verified_at=created_at,
                last_accessed_at=created_at,
                members=member_records,
            )
            self._repo.publish_artifact(record)
            return self._verified(record, outcome)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        finally:
            stop.set()
            heartbeat.join(timeout=2)


_artifact_caches: dict[tuple[int, str], ArtifactCache] = {}
_artifact_caches_lock = threading.Lock()


def artifact_cache_for(catalog_path: str) -> ArtifactCache:
    """Return the process-local cache service for one control-plane path.

    The PID is part of the key so a fork can never reuse its parent's SQLite
    connection. Services are closed explicitly by ``close_cache_services``.
    """

    key = (os.getpid(), str(Path(catalog_path).resolve()))
    with _artifact_caches_lock:
        cache = _artifact_caches.get(key)
        if cache is None:
            cache = ArtifactCache(Path(key[1]))
            _artifact_caches[key] = cache
        return cache


def close_artifact_caches() -> None:
    """Close and forget every artifact-cache handle owned by this process."""

    pid = os.getpid()
    with _artifact_caches_lock:
        owned = [key for key in _artifact_caches if key[0] == pid]
        caches = [_artifact_caches.pop(key) for key in owned]
    for cache in caches:
        cache.close()


__all__ = [
    "CACHE_MANIFEST_NAME",
    "ArtifactCache",
    "VerifiedArtifact",
    "artifact_cache_for",
    "close_artifact_caches",
]
