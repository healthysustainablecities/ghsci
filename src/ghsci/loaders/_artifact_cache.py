"""Shared durable artifact cache for loaders (per ``docs/architecture/CACHING.md``).

Loaders produce two kinds of expensive artifact:

- **Tier 1 — source downloads** (OSM region extract, population country raster):
  identified by their *source* (extract id, country+year), so the same bytes serve
  every project in that region. They live in the cross-project cache root
  (``ctx.cache_dir/<namespace>``).
- **Tier 2 — derived computations** (parsed GeoParquet, the routable network graph,
  GTFS stop stats): identified by their *inputs* (the loader's
  ``input_fingerprint`` — params + upstream identity + source content), so any
  config/param change re-derives. They live in the per-project artifact root
  (``ctx.artifact_dir/<namespace>``), and their *catalog* identity is
  additionally project-scoped by ``get_or_build_cached`` — a content key alone
  would make two projects with identical inputs fight over one catalog row.

Before this module each loader hand-rolled the same stage→hash→atomic-promote dance
(``OsmLoader._standardized_landing``, ``NetworkLoader`` persist, ``_population_fetch``).
The single primitive here is ``get_or_build``: it checks the durable landing **before**
the expensive op (the property the old network cache lacked — it content-addressed the
*output*, so it could only skip the parquet *write*, never the graph *build*).

Invalidation is by construction: the cache key is an input fingerprint, so a changed
input → a different key → a miss → a rebuild. ``force_refresh`` (the per-apply operational
bust) turns every hit into a miss.

Fail-soft like the rest of the cache layer: when a durable root is ``None`` (legacy
callers / tests that plumb no ``artifact_dir``/``cache_dir``) the artifact lands in the
per-run scratch dir instead — the loader recomputes each run rather than failing.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from ghsci._hashing import canonical_digest, sha256_file
from ghsci.cache.artifacts import artifact_cache_for, stage_members
from ghsci.domain import CacheAccessOutcome
from ghsci.storage.interfaces.cache_catalog import CacheArtifactMember
from ghsci.storage.interfaces.loader_manifest import RequiredArtifact

if TYPE_CHECKING:
    from ghsci.loaders.types import LoaderContext

CacheTier = Literal[1, 2]


@dataclass(frozen=True)
class CacheBuildResult:
    """The immutable landing selected for a loader plus observable cache outcome."""

    root_path: Path
    outcome: CacheAccessOutcome
    member_sha256: dict[str, str] | None = None
    catalog_key: str | None = None


def required_artifact(
    cached: CacheBuildResult, members: Sequence[str]
) -> RequiredArtifact:
    """Record the member proof already established by artifact publication."""
    digests = cached.member_sha256 or {}
    return RequiredArtifact(
        root_path=cached.root_path,
        catalog_key=cached.catalog_key,
        members=tuple(
            CacheArtifactMember(
                member_name=name,
                content_sha256=digests.get(name)
                or sha256_file(cached.root_path / name),
                size_bytes=(cached.root_path / name).stat().st_size,
            )
            for name in members
        ),
    )


def required_artifacts_available(
    artifacts: Sequence[RequiredArtifact],
    catalog_path: Path | None,
    *,
    allow_replacement: bool = False,
) -> bool:
    """Verify and touch leased generations; fully hash uncatalogued artifacts.

    The catalog owns its periodic full-hash policy. Direct/unbound callers have
    no verification ledger, so must prove their bytes on every reuse.
    """
    for artifact in artifacts:
        if artifact.catalog_key is not None and catalog_path is not None:
            cached = artifact_cache_for(str(catalog_path.resolve())).lookup(
                artifact.root_path.parent, artifact_key=artifact.catalog_key
            )
            if cached is None:
                return False
            if cached.root_path != artifact.root_path:
                # A refresh can replace a healthy generation for the same key.
                # Only a fresh derive can adopt its new paths and digests.
                # Rehydrating the old output still requires the exact generation.
                if not allow_replacement or {m.member_name for m in cached.members} != {
                    m.member_name for m in artifact.members
                }:
                    return False
                continue
            if {m.member_name: m for m in cached.members} != {
                m.member_name: m for m in artifact.members
            }:
                return False
            continue
        for member in artifact.members:
            path = artifact.root_path / member.member_name
            if (
                path.is_symlink()
                or not path.resolve().is_relative_to(artifact.root_path.resolve())
                or not path.is_file()
                or path.stat().st_size != member.size_bytes
                or sha256_file(path) != member.content_sha256
            ):
                return False
    return True


def fingerprint(*parts: Any) -> str:
    """Stable hex digest over ``parts`` as the cache key.

    Canonical JSON (``sort_keys`` + ``default=str``) so dict ordering doesn't perturb
    the hash and non-JSON types (Path, UUID, tuple) round-trip stably — the same
    serialization discipline the runner's idempotency key uses.
    """
    return canonical_digest(parts)


def durable_base(ctx: LoaderContext, namespace: str, *, tier: CacheTier) -> Path:
    """The durable root for ``namespace`` at ``tier``.

    - Tier 1 → ``ctx.cache_dir/<namespace>`` — ``cache_dir`` is the SHARED
      cross-project root, so ``namespace`` is the source/role name (``"osm"``,
      ``"population"``).
    - Tier 2 → ``ctx.artifact_dir/<namespace>`` — ``artifact_dir`` is ALREADY the
      per-role durable dir (``…/artifacts/<project>/<role>``), so ``namespace`` is
      the artifact *kind* within the role (``"standardized"``, ``"graph"``,
      ``"stats"``), not the role name.

    Falls back to a per-run scratch subdir when the tier's durable root is ``None``
    (no cross-project cache / no artifact root plumbed) so the loader degrades to
    recompute-each-run rather than raising.
    """
    if tier == 1:
        # ``cache.enabled`` is a true global switch. Source bytes fall back to
        # this run's scratch rather than silently persisting under cache.dir.
        root = ctx.cache_dir if ctx.cache_enabled else None
        scratch_fallback = ctx.raw_dir
    else:
        root = ctx.artifact_dir
        scratch_fallback = ctx.standardized_dir
    base = root if root is not None else scratch_fallback
    return base / namespace


def get_or_build(
    landing_dir: Path,
    members: Sequence[str],
    build: Callable[[Path], None],
    *,
    force: bool = False,
) -> Path:
    """Return ``landing_dir``, building its ``members`` exactly once.

    **HIT** — every file in ``members`` already exists under ``landing_dir`` (and
    ``force`` is false): return immediately; ``build`` is **never called** (this is what
    skips the expensive download/compute on a rebuild).

    **MISS** (or ``force``) — run ``build(staging)`` to write every ``members`` file into
    a fresh staging dir, then atomically promote staging → ``landing_dir``. ``build`` owns
    writing exactly the declared member filenames into the dir it is handed.

    ``force`` (the per-apply ``ctx.force_refresh``) forces a rebuild even on a warm cache:
    the stale landing is removed first so the fresh artifact replaces it.

    Concurrency note: the staging-then-rename keeps a crash mid-build from leaving a
    half-written landing that a later run would treat as a hit. No inter-process lock
    is needed, but "single-writer per project DB" is not the reason — a Tier-1 landing
    is shared across projects, and two projects can apply at once. What makes that safe
    is that each build stages privately and a lost promote is accepted rather than
    raised (see below); the same key means the same bytes, so whichever copy lands wins.
    """
    landing_dir = Path(landing_dir)
    if not force and all((landing_dir / m).exists() for m in members):
        return landing_dir

    # Staging is private to THIS build. A shared name is safe for Tier 2 (per
    # project, single writer) but not for Tier 1, whose landing is shared by
    # every project in a region — and two projects can apply at once, since an
    # active workflow is scoped per project. Two builders on one shared name
    # meant the second one's rmtree deleted the first's half-built artifact,
    # failing that apply on a file it had just written.
    staging = (
        landing_dir.parent
        / f".staging_{landing_dir.name}.{os.getpid()}.{uuid4().hex[:8]}"
    )
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        # Shared with the leased catalog path (cache/artifacts.stage_members):
        # the declared-members check must not drift between the two dances.
        stage_members(staging, members, build)
        # Promote: replace any stale landing (force-refresh or a prior partial) with
        # the freshly-staged dir. rmtree+rename is atomic enough for single-writer v1.
        landing_dir.parent.mkdir(parents=True, exist_ok=True)
        if landing_dir.exists():
            shutil.rmtree(landing_dir, ignore_errors=True)
        try:
            staging.rename(landing_dir)
        except OSError:
            # Someone promoted the same key between the rmtree above and this
            # rename. Promotion is the last step of a build, so their landing is
            # complete and identical by construction (same key = same inputs) —
            # take theirs rather than failing an apply over a cache.
            if not all((landing_dir / m).exists() for m in members):
                raise
            shutil.rmtree(staging, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return landing_dir


def get_or_build_cached(
    ctx: LoaderContext,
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
) -> CacheBuildResult:
    """Build through the SQLite catalog when one is bound.

    Unbound tests retain the small filesystem primitive. With caching disabled,
    source artifacts land in scratch and durable serving artifacts rebuild
    without reuse.

    Tier-2 landings (under ``ctx.artifact_dir``) get their catalog identity
    scoped by project here. The content-derived ``artifact_key`` is
    project-agnostic while the landing directory is per-project, so two
    projects with identical inputs would otherwise share ONE catalog row
    across two landings — each apply reading the other's path as corrupt,
    republishing the row at its own landing, and orphaning the loser's
    directory. Scoping keeps rows 1:1 with landings. Tier-1 landings (the
    shared cache root) keep the unscoped key: cross-project sharing is the
    point there. Owned by the primitive, not the call sites, so a future
    Tier-2 writer cannot reintroduce the collision by forgetting it.
    """

    return get_or_build_cached_at(
        cache_enabled=ctx.cache_enabled,
        cache_catalog_path=ctx.cache_catalog_path,
        landing_dir=landing_dir,
        members=members,
        build=build,
        artifact_key=_catalog_key(ctx, landing_dir, artifact_key),
        artifact_kind=artifact_kind,
        producer=producer,
        producer_version=producer_version,
        input_manifest=input_manifest,
        force=force,
    )


def _catalog_key(ctx: LoaderContext, landing_dir: Path, artifact_key: str) -> str:
    """``artifact_key`` as the catalog stores it: project-scoped for a Tier-2
    landing (see ``get_or_build_cached``), unchanged for a Tier-1 one."""
    if ctx.artifact_dir is not None and Path(landing_dir).is_relative_to(
        ctx.artifact_dir
    ):
        return fingerprint("project", str(ctx.project_id), artifact_key)
    return artifact_key


def lookup_cached(
    ctx: LoaderContext, landing_dir: Path, *, artifact_key: str
) -> CacheBuildResult | None:
    """The cataloged artifact ``get_or_build_cached`` would hit, or ``None``.

    Never builds. ``None`` too when no catalog is bound or caching is off: an
    uncatalogued landing records no member digests to prove what it holds.
    """
    return lookup_cached_at(
        cache_enabled=ctx.cache_enabled,
        cache_catalog_path=ctx.cache_catalog_path,
        landing_dir=landing_dir,
        artifact_key=_catalog_key(ctx, landing_dir, artifact_key),
    )


def lookup_cached_at(
    *,
    cache_enabled: bool,
    cache_catalog_path: Path | None,
    landing_dir: Path,
    artifact_key: str,
) -> CacheBuildResult | None:
    """``lookup_cached`` without a ``LoaderContext``, as ``get_or_build_cached_at``.
    A probe, so it counts no cache outcome: the fetch that follows counts its own."""
    if not cache_enabled or cache_catalog_path is None:
        return None
    artifact = artifact_cache_for(str(cache_catalog_path.resolve())).lookup(
        landing_dir, artifact_key=artifact_key
    )
    if artifact is None:
        return None
    return CacheBuildResult(
        root_path=artifact.root_path,
        outcome=artifact.outcome,
        member_sha256={
            member.member_name: member.content_sha256 for member in artifact.members
        },
    )


def get_or_build_cached_at(
    *,
    cache_enabled: bool,
    cache_catalog_path: Path | None,
    landing_dir: Path,
    members: Sequence[str],
    build: Callable[[Path], None],
    artifact_key: str,
    artifact_kind: str,
    producer: str,
    producer_version: str,
    input_manifest: dict[str, Any] | None = None,
    force: bool = False,
) -> CacheBuildResult:
    """``get_or_build_cached`` without a ``LoaderContext`` — the same tier
    routing driven by explicit values, so the source-prefetch stage (which has
    no loader context) lands artifacts through the identical code path and
    key discipline as the loader itself."""
    if cache_enabled and cache_catalog_path is not None:
        artifact = artifact_cache_for(str(cache_catalog_path.resolve())).get_or_build(
            landing_dir,
            members,
            build,
            artifact_key=artifact_key,
            artifact_kind=artifact_kind,
            producer=producer,
            producer_version=producer_version,
            input_manifest=input_manifest,
            force=force,
        )
        _count_cache_outcome(artifact.outcome)
        return CacheBuildResult(
            root_path=artifact.root_path,
            outcome=artifact.outcome,
            catalog_key=artifact_key,
            member_sha256={
                member.member_name: member.content_sha256 for member in artifact.members
            },
        )
    existed = not force and all((landing_dir / member).is_file() for member in members)
    root_path = get_or_build(
        landing_dir,
        members,
        build,
        force=force or not cache_enabled,
    )
    outcome: CacheAccessOutcome = (
        "hit" if existed and cache_enabled else "forced" if force else "built"
    )
    _count_cache_outcome(outcome)
    return CacheBuildResult(root_path=root_path, outcome=outcome)


def kept_values(
    *,
    cache_dir: Path | None,
    catalog_path: Path | None,
    cache_enabled: bool,
    key: str,
    kind: str,
    member: str,
    producer: str,
    version: str,
    input_manifest: dict[str, Any],
    read: Callable[[], list[float]],
    count: int,
    check: Callable[[list[float]], list[float]] = lambda values: values,
) -> list[float]:
    """A short list of ``count`` numbers ``read`` once per ``key`` and kept in the
    shared download store under ``cache_dir`` as JSON. The count, then ``check``,
    pass what ``read`` gives before it is kept, and what is read back. With no ``cache_dir``, or the
    cache off, it is read every time and nothing is written. A kept file that does
    not read back is read again once; a ``read`` that fails is not retried."""
    import json

    def checked(values: list[float]) -> list[float]:
        if len(values) != count:
            raise ValueError(f"{kind}: {len(values)} values, not {count}")
        return check(values)

    if cache_dir is None or not cache_enabled:
        return checked(read())

    def keep(staging: Path) -> None:
        (staging / member).write_text(json.dumps(checked(read())))

    def kept(*, again: bool) -> Path:
        return (
            get_or_build_cached_at(
                cache_enabled=True,
                cache_catalog_path=catalog_path,
                landing_dir=Path(cache_dir) / key[:16],
                members=[member],
                build=keep,
                artifact_key=key,
                artifact_kind=kind,
                producer=producer,
                producer_version=version,
                input_manifest=input_manifest,
                force=again,
            ).root_path
            / member
        )

    path = kept(again=False)
    try:
        return checked([float(v) for v in json.loads(path.read_text())])
    except ValueError:
        # damaged as kept (JSON's own error is a ValueError too): read once more
        return checked([float(v) for v in json.loads(kept(again=True).read_text())])


def _kept_slot(
    landing_dir: Path, artifact_key: str, content_id: str
) -> tuple[str, Path]:
    key = fingerprint(artifact_key, "kept_copy", content_id)
    return key, Path(landing_dir).parent / f"kept-{key[:16]}"


def keep_copy(
    *,
    cache_enabled: bool,
    cache_catalog_path: Path | None,
    landing_dir: Path,
    artifact_key: str,
    content_id: str,
    root: Path,
    members: Sequence[str],
    artifact_kind: str,
    producer: str,
) -> None:
    """Keep ``members`` of ``root`` (the artifact ``artifact_key`` as it is now)
    under a key of their content, ``content_id``: a forced refetch replaces the
    artifact's slot, never this copy, so a project pinned to these bytes still
    finds them (``kept_copy``). Hard links where the filesystem allows, so it
    costs no space while the slot holds the same bytes. Nothing without a
    catalog: no slot is shared then."""
    if not cache_enabled or cache_catalog_path is None:
        return
    key, landing = _kept_slot(landing_dir, artifact_key, content_id)

    def build(staging: Path) -> None:
        for member in members:
            try:
                os.link(root / member, staging / member)
            except OSError:
                shutil.copy2(root / member, staging / member)

    get_or_build_cached_at(
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        landing_dir=landing,
        members=members,
        build=build,
        artifact_key=key,
        artifact_kind=artifact_kind,
        producer=producer,
        producer_version="1",
        input_manifest={"copy_of": artifact_key, "content": content_id},
    )


def kept_copy(
    *,
    cache_enabled: bool,
    cache_catalog_path: Path | None,
    landing_dir: Path,
    artifact_key: str,
    content_id: str,
) -> Path | None:
    """The root of the copy ``keep_copy`` kept of ``content_id``, if still there."""
    key, landing = _kept_slot(landing_dir, artifact_key, content_id)
    found = lookup_cached_at(
        cache_enabled=cache_enabled,
        cache_catalog_path=cache_catalog_path,
        landing_dir=landing,
        artifact_key=key,
    )
    return None if found is None else found.root_path


def _count_cache_outcome(outcome: str) -> None:
    from ghsci.performance import current_task_performance

    recorder = current_task_performance()
    if recorder is not None:
        recorder.increment(f"artifact_cache_{outcome}")


__all__ = [
    "CacheTier",
    "CacheBuildResult",
    "durable_base",
    "fingerprint",
    "get_or_build",
    "get_or_build_cached",
    "get_or_build_cached_at",
    "keep_copy",
    "kept_copy",
    "kept_values",
    "lookup_cached",
    "lookup_cached_at",
]
