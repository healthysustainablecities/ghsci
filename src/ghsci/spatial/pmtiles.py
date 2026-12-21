"""Build-plane PMTiles materialization and atomic publication.

DuckDB streams each baseline layer to FlatGeobuf; tippecanoe builds the
multi-zoom archive once. The request path then serves immutable archive bytes
instead of rescanning/reprojecting canonical tables for every viewport tile.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ghsci._hashing import canonical_digest, sha256_file, tagged_digest
from ghsci.principal import current_principal, set_request_principal
from ghsci.spatial._publish import durable_link as _durable_link
from ghsci.spatial._publish import durable_replace as _durable_replace
from ghsci.spatial._publish import published_elsewhere
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.file_asset import FileAssetRow

_log = logging.getLogger("ghsci.spatial.pmtiles")


FeaturePolicy = Literal["adaptive_drop", "drop_densest"]
"""How a layer meets tippecanoe's per-tile budget.

The contract is: tiles are COMPLETE wherever they fit the budget, and degrade
by REPRESENTATION — never by silently deleting analytical rows — where they
don't. Analytical readouts (choropleth values, stats, KPIs) always come from
the values API and the rasters, never from tile contents, so tile
degradation is visual-only. Every feature an archive DOES contain carries its
real ``id`` property, so hover resolves identically at every zoom.

``adaptive_drop`` — point layers. ``--drop-densest-as-needed`` bounded by
``--maximum-tile-bytes``, with ``--drop-rate=1`` still disarming tippecanoe's
independent 2.5×-per-zoom point thinning (the mechanism that once shipped 863
of 33,598 points at z10 while flagged complete). Tiles are complete wherever
they fit the budget — measured on Rome (442,538 points): byte-identical to a
no-limits build from z13 up; over-budget low zooms thin densest-first, so only
points hidden under other points are elided and sparse fringes keep everything.
Worst tile 11.6 MB → 1.03 MB, archive 189 → 53 MB.

``drop_densest`` — impressionistic layers only (network). Tippecanoe's default
budgets with densest-first dropping; never for anything a choropleth is painted
from.
"""


@dataclass(frozen=True)
class TileBuildSpec:
    type_slug: str
    minzoom: int
    maxzoom: int
    feature_policy: FeaturePolicy = "adaptive_drop"
    max_tile_bytes: int = 1_250_000
    """Uncompressed per-tile budget for ``adaptive_drop`` (~350-500 KB gzipped
    on the wire)."""
    detail_minzoom: int | None = None
    """First zoom whose features keep their properties (``id``, ``name``). Below
    it the archive holds the same features with none, built as a second pass and
    joined: enough for the map's density shading, at a fraction of the bytes (an
    ``id`` is a 36-character string per point per zoom). ``None``: every zoom
    keeps them. The manifest passes it on, so the map knows where dots start."""


DEFAULT_TILE_BUILDS = (
    TileBuildSpec("network", minzoom=0, maxzoom=14, feature_policy="drop_densest"),
    # The map draws sample points as a density shading below z14 and as dots from
    # z14, where 30 m apart they separate on screen. The shading needs positions,
    # not ids, so z9-13 carry no properties; below z9 a city is a few centimetres
    # wide and nothing is built. Girona: 20.0 MB at z0-14 with ids -> 2.2 MB, z14
    # byte-identical. A single city fits its region at z9 or closer.
    TileBuildSpec(
        "sample_point",
        minzoom=9,
        maxzoom=14,
        feature_policy="adaptive_drop",
        detail_minzoom=14,
    ),
)


#: Hard feature ceiling for a DYNAMICALLY generated tile.
#:
#: The archive path meets its budget through tippecanoe (`--maximum-tile-bytes`
#: for points). The dynamic fallback has no such
#: help, and it is the path in use whenever an archive is missing — a
#: misconfigured box, or a build still in flight. Unbounded, it will happily
#: serve every feature in the region: measured on the deployed Mexicali region,
#: 36.7 MB / 11.7 s for one z8 grid tile, 10.4 MB for its sample points and
#: 4.8 MB for its network.
#:
#: Sized against ``TileBuildSpec.max_tile_bytes`` (1.25 MB) so a bounded
#: fallback tile costs about what a budgeted archive tile costs. Measured on
#: Rome's sample points, an MVT feature with id and name runs ~55 bytes, so
#: 20,000 lands near 1.1 MB. The figure is deliberately measured rather than
#: derived: a first guess of 30,000 produced 1.65 MB tiles, over budget.
MAX_DYNAMIC_TILE_FEATURES = 20_000


class TippecanoeUnavailableError(RuntimeError):
    """The configured tippecanoe (or its tile-join sibling) cannot be resolved."""


#: First tippecanoe that can write a PMTiles archive at all. Earlier builds
#: accept ``--output=x.pmtiles`` and then fail inside the run, which reads as a
#: generic subprocess error and is swallowed as an optional-layer failure — so
#: the deployment serves dynamic MVT forever and looks healthy. Observed on a
#: production box carrying tippecanoe 1.36.0: no archive for any layer of any
#: project, and a 36.7 MB / 11.7 s tile at z8 on a 1.38M-cell region.
_MINIMUM_TIPPECANOE = (2, 17)


def _require_pmtiles_support(executable: str) -> None:
    """Fail loudly, and by name, when tippecanoe cannot write PMTiles.

    A version this old is a deployment fault, not a per-layer hiccup, so it
    raises ``TippecanoeUnavailableError`` — the one exception the orchestrator
    reports as a named cause rather than an anonymous failure.
    """
    try:
        completed = subprocess.run(  # noqa: S603 - fixed argv, resolved path
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise TippecanoeUnavailableError(
            f"tippecanoe at {executable!r} could not be run: {exc}"
        ) from exc
    # tippecanoe prints its banner on stderr ("tippecanoe v2.79.0").
    banner = f"{completed.stderr} {completed.stdout}".strip()
    match = re.search(r"v?(\d+)\.(\d+)", banner)
    if match is None:
        # Unreadable banner is not evidence of a bad build; let the run proceed
        # and fail on its own terms rather than blocking a working deployment.
        _log.warning("could not parse tippecanoe version from %r", banner[:120])
        return
    version = (int(match.group(1)), int(match.group(2)))
    if version < _MINIMUM_TIPPECANOE:
        raise TippecanoeUnavailableError(
            f"tippecanoe {version[0]}.{version[1]} at {executable!r} cannot write "
            f"PMTiles archives; {_MINIMUM_TIPPECANOE[0]}.{_MINIMUM_TIPPECANOE[1]} "
            "or newer is required (see docs/DEPLOY.md). Without it every layer "
            "falls back to dynamic MVT, which is unbounded in size and "
            "regenerated per viewport."
        )


def _tippecanoe_command(
    *,
    executable: str,
    source: Path,
    output: Path,
    spec: TileBuildSpec,
    exclude_all: bool = False,
) -> list[str]:
    command = [
        executable,
        "--force",
        f"--output={output}",
        f"--layer={spec.type_slug}",
        f"--minimum-zoom={spec.minzoom}",
        f"--maximum-zoom={spec.maxzoom}",
        "--read-parallel",
        "--generate-ids",
    ]
    if exclude_all:
        command.append("--exclude-all")
    if spec.feature_policy == "drop_densest":
        command.extend(
            [
                "--drop-densest-as-needed",
                "--extend-zooms-if-still-dropping",
            ]
        )
    else:  # adaptive_drop
        # --drop-rate=1 disarms point thinning (independent of any ceiling);
        # the ceiling that remains is the explicit byte budget, met by
        # densest-first dropping ONLY in tiles that exceed it.
        command.extend(
            [
                "--drop-densest-as-needed",
                "--drop-rate=1",
                f"--maximum-tile-bytes={spec.max_tile_bytes}",
            ]
        )
    command.append(str(source))
    return command


def _run_build_tool(command: list[str], *, timeout_s: int, label: str) -> None:
    completed = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"{command[0]} failed for {label} "
            f"(exit {completed.returncode}): "
            f"{completed.stderr[-2_000:]}"
        )


def layer_log_extra(
    *,
    spec: TileBuildSpec,
    export_s: float,
    build_s: float,
    archive_bytes: int,
) -> dict[str, object]:
    """Per-layer build metrics, in the vocabulary the JSON formatter keeps.

    ``STRUCTURED_LOG_FIELDS`` is a whitelist and every key outside it is
    dropped SILENTLY — no error, no output (``ghsci.observability`` documents
    the trap, and this logger fell into it: London's build emitted three
    records carrying nothing but the event name). So reuse the existing field
    names rather than minting per-caller ones.
    """
    return {
        "event": "pmtiles_layer_built",
        "component": "pmtiles",
        "operation": spec.type_slug,
        "duration_ms": round((export_s + build_s) * 1000),
        "stage_seconds": {"export": round(export_s, 3), "build": round(build_s, 3)},
        "output_bytes": archive_bytes,
    }


def _archive_inputs(
    project_backend: ProjectBackend, spec: TileBuildSpec
) -> dict[str, Any]:
    """Everything an archive's contents depend on, as a comparable dict. Its
    digest is the archive's revision, so its name.

    ``features`` is the layer's rows, a digest every write to them moves: a new data generation whose layer did not change names the archive another
    generation already built, and takes it (``published_elsewhere``).
    """
    return {
        "minzoom": spec.minzoom,
        "maxzoom": spec.maxzoom,
        "max_tile_bytes": spec.max_tile_bytes,
        "feature_policy": spec.feature_policy,
        "detail_minzoom": spec.detail_minzoom,
        "features": project_backend.feature.digest_current_features(
            feature_type_slug=spec.type_slug
        ),
    }


def scope_digest(project_backend: ProjectBackend, grain: str) -> str:
    """Identity of ``grain``'s reporting scope (``reporting_scope_feature_ids``):
    the analysis region and the containment edges that put features inside it."""
    return tagged_digest(
        "reporting_scope",
        project_backend.feature.digest_current_features(feature_type_slug="region"),
        project_backend.feature_relationship.digest_current_relationship_lineage(
            relationship_kind="spatial_containment", child_type_slug=grain
        ),
    )


REVISION_RE = re.compile(r"[0-9a-f]{12}")
"""An archive's revision: 12 hex digits, a digest of what it was built from."""


def archive_name(type_slug: str, revision: str | None) -> str:
    """The published file name of one layer's archive.

    An archive is ``<slug>.<revision>.pmtiles``, the revision a digest of what
    it was built from (``_archive_inputs``), and, once published, is never
    rewritten: new inputs are a new file. That is what keeps true the one-year
    ``immutable`` URL that names it (``?r=<revision>``) — the URL's bytes cannot
    change while the file exists. A plain ``<slug>.pmtiles`` (``revision`` None)
    is what generations built before revisions hold; it is still served.
    """
    if revision is None:
        return f"{type_slug}.pmtiles"
    return f"{type_slug}.{revision}.pmtiles"


def _revision_pointer(generation_dir: Path, type_slug: str) -> Path:
    return generation_dir / f"{type_slug}.revision"


def _read_revision(pointer: Path) -> str | None:
    try:
        text = pointer.read_text().strip()
    except OSError:
        return None
    return text if REVISION_RE.fullmatch(text) else None


def published_archives(generation_dir: Path) -> dict[str, str | None]:
    """``{type_slug: revision}`` for every archive PUBLISHED in a generation
    directory; ``revision`` is ``None`` for a plain geometry archive.

    A layer's pointer (``<slug>.revision``) says which of its revisions is
    current, and counts only while that file exists. Staged temps are hidden
    files and never count.
    """
    try:
        names = [
            path.name
            for path in generation_dir.iterdir()
            if not path.name.startswith(".")
        ]
    except OSError:
        return {}
    published: dict[str, str | None] = {
        name.removesuffix(".pmtiles"): None
        for name in names
        if name.endswith(".pmtiles") and name.count(".") == 1
    }
    for name in names:
        if not name.endswith(".revision"):
            continue
        slug = name.removesuffix(".revision")
        revision = _read_revision(generation_dir / name)
        if (
            revision is not None
            and (generation_dir / archive_name(slug, revision)).is_file()
        ):
            published[slug] = revision
    return published


def _publish_revision(
    generation_dir: Path, type_slug: str, revision: str | None
) -> None:
    """Make ``revision`` the layer's current archive (``None``: the plain one),
    then delete every other revision but the one it replaces.

    Written after the archive exists, so a crash leaves readers on the previous
    revision, never on a file that is not there. The replaced revision stays: a
    client holding the manifest from before this publish keeps requesting its
    URL until it refetches — the same floor ``_prune_old_generations`` keeps for
    whole generations. Everything older, and any orphan a crash left, goes.
    """
    pointer = _revision_pointer(generation_dir, type_slug)
    previous = _read_revision(pointer)
    if revision is None:
        pointer.unlink(missing_ok=True)
    else:
        staged = generation_dir / f".{type_slug}-{uuid4().hex}.revision"
        staged.write_text(revision)
        _durable_replace(staged, pointer)
    keep = {revision, previous}
    name = re.compile(rf"{re.escape(type_slug)}\.({REVISION_RE.pattern})\.pmtiles")
    for path in generation_dir.glob(f"{type_slug}.*.pmtiles"):
        match = name.fullmatch(path.name)
        if match is not None and match[1] not in keep:
            path.unlink(missing_ok=True)


def _prune_old_generations(
    tiles_root: Path, *, current: str, keep: int = 2
) -> tuple[int, int]:
    """Delete all but the newest ``keep`` generation directories.

    ``keep=2`` is the floor, not a tunable ambition: the API serves the
    PREVIOUS generation while a rebuild is in flight (``layers.py``), so the
    current one plus one predecessor must survive. Archives carry long-lived
    immutable URLs, which is why nothing pruned them before — 2.9 GB of stale
    generations on one dev checkout is what that bought. Returns
    ``(dirs_pruned, bytes_pruned)``.
    """
    doomed = _doomed_generations(tiles_root, current=current, keep=keep)
    pruned_dirs = len(doomed)
    pruned_bytes = _freed_bytes(doomed)
    for gen in doomed:
        shutil.rmtree(gen, ignore_errors=True)
    if pruned_dirs:
        _log.info(
            "pruned %d stale tile generation(s), %.1f MiB",
            pruned_dirs,
            pruned_bytes / 2**20,
            extra={
                "event": "pmtiles_generations_pruned",
                "component": "pmtiles",
                "dirs": pruned_dirs,
                "bytes": pruned_bytes,
            },
        )
    return (pruned_dirs, pruned_bytes)


def prune_tile_generations(
    tiles_root: Path, *, current: str, keep: int = 2, dry_run: bool = False
) -> tuple[int, int]:
    """Public entry to the generation pruner, for maintenance callers.

    The build-tail call keeps a project tidy only while it still builds; a
    project that stops rebuilding keeps its stale generations forever, which
    is what the reclaim endpoint fixes. ``dry_run`` reports the same
    ``(dirs, bytes)`` without deleting. The keep rule is unchanged: the newest
    ``keep`` directories by mtime plus, always, ``current``."""
    if not dry_run:
        return _prune_old_generations(tiles_root, current=current, keep=keep)
    doomed = _doomed_generations(tiles_root, current=current, keep=keep)
    return (len(doomed), _freed_bytes(doomed))


def _doomed_generations(tiles_root: Path, *, current: str, keep: int) -> list[Path]:
    """The generation directories the keep rule drops: all but the newest
    ``keep`` by mtime, never ``current``."""
    if not tiles_root.is_dir():
        return []
    generations = sorted(
        (p for p in tiles_root.iterdir() if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    keep_set = set(generations[:keep])
    keep_set |= {p for p in generations if p.name == current}
    return [p for p in generations if p not in keep_set]


def _freed_bytes(doomed: list[Path]) -> int:
    """What deleting ``doomed`` frees. An archive a kept generation linked
    (unchanged, so not built again) frees nothing until its last link goes."""
    links: dict[tuple[int, int], list[os.stat_result]] = {}
    for path in (f for p in doomed for f in p.rglob("*") if f.is_file()):
        stat = path.stat()
        links.setdefault((stat.st_dev, stat.st_ino), []).append(stat)
    return sum(s[0].st_size for s in links.values() if len(s) == s[0].st_nlink)


def _sweep_stale_temps(generation_dir: Path) -> None:
    """Remove staged temps a crashed or timed-out earlier build left behind."""
    for pattern in (".*.fgb", ".*.pmtiles", ".*.pmtiles-journal", ".*.revision"):
        for stale in generation_dir.glob(pattern):
            stale.unlink(missing_ok=True)


def _build_archive(
    *,
    project_backend: ProjectBackend,
    spec: TileBuildSpec,
    generation_dir: Path,
    executable: str,
    timeout_s: int,
    revision: str | None = None,
) -> tuple[float, float]:
    """Build ``generation_dir/archive_name(slug, revision)``; returns
    (export_s, build_s)."""
    destination = generation_dir / archive_name(spec.type_slug, revision)
    source = generation_dir / f".{spec.type_slug}-{uuid4().hex}.fgb"
    temporary = generation_dir / f".{spec.type_slug}-{uuid4().hex}.pmtiles"
    try:
        started = time.perf_counter()
        project_backend.feature.export_layer_flatgeobuf(
            type_slug=spec.type_slug,
            output_path=source,
        )
        export_s = time.perf_counter() - started
        started = time.perf_counter()
        _build_tiles(
            executable=executable,
            source=source,
            output=temporary,
            spec=spec,
            timeout_s=timeout_s,
        )
        build_s = time.perf_counter() - started
        _durable_replace(temporary, destination)
    finally:
        source.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)
    return export_s, build_s


def _build_tiles(
    *, executable: str, source: Path, output: Path, spec: TileBuildSpec, timeout_s: int
) -> None:
    """One tippecanoe pass, or, for a spec with ``detail_minzoom``, two (the zooms
    below it with no properties, the rest with them) joined into ``output``."""
    if spec.detail_minzoom is None:
        _run_build_tool(
            _tippecanoe_command(
                executable=executable, source=source, output=output, spec=spec
            ),
            timeout_s=timeout_s,
            label=spec.type_slug,
        )
        return
    tile_join = Path(executable).with_name("tile-join")
    if not tile_join.is_file():
        raise TippecanoeUnavailableError(
            f"tile-join not found next to tippecanoe at {executable!r}; it ships "
            "with tippecanoe and joins the two passes of a split build"
        )
    coarse = replace(spec, maxzoom=spec.detail_minzoom - 1, detail_minzoom=None)
    detail = replace(spec, minzoom=spec.detail_minzoom, detail_minzoom=None)
    # ``.pmtiles`` last: tippecanoe picks the format from it, and the stale-temp
    # sweep matches it.
    parts = [output.with_suffix(f".{part}.pmtiles") for part in ("coarse", "detail")]
    try:
        for part_spec, part, exclude_all in zip(
            (coarse, detail), parts, (True, False), strict=True
        ):
            _run_build_tool(
                _tippecanoe_command(
                    executable=executable,
                    source=source,
                    output=part,
                    spec=part_spec,
                    exclude_all=exclude_all,
                ),
                timeout_s=timeout_s,
                label=spec.type_slug,
            )
        # Each pass already met its per-tile budget; tile-join's own default
        # limit (500 KB) would silently drop a budgeted tile above it.
        _run_build_tool(
            [
                str(tile_join),
                "--force",
                "--quiet",
                "--no-tile-size-limit",
                f"--output={output}",
                *map(str, parts),
            ],
            timeout_s=timeout_s,
            label=spec.type_slug,
        )
    finally:
        for part in parts:
            part.unlink(missing_ok=True)


def materialize_pmtiles(
    *,
    project_backend: ProjectBackend,
    artifact_root: Path,
    data_generation: str,
    tippecanoe_path: str = "tippecanoe",
    timeout_s: int = 600,
    specs: tuple[TileBuildSpec, ...] = DEFAULT_TILE_BUILDS,
    attributions: Sequence[str] = (),
) -> list[FileAssetRow]:
    """Build available heavy layers and atomically publish serving assets.

    ``attributions`` are the data credits written into each archive's metadata;
    the caller reads them (``catalog.attribution``), so the spatial core the
    indicator code hash covers never imports the loader catalogue.

    Every layer builds at once (subprocesses overlap; DuckDB exports serialize
    on the backend's connection). A failure
    in one optional layer is logged and leaves the dynamic MVT fallback
    available; successfully published siblings remain usable.
    """
    attributions = sorted(set(attributions) - {""})
    executable = shutil.which(tippecanoe_path)
    if executable is None:
        raise TippecanoeUnavailableError(
            f"tippecanoe executable not found: {tippecanoe_path!r}"
        )
    _require_pmtiles_support(executable)

    generation_dir = artifact_root / "tiles" / data_generation
    generation_dir.mkdir(parents=True, exist_ok=True)
    _sweep_stale_temps(generation_dir)

    def build_one(spec: TileBuildSpec) -> FileAssetRow | None:
        if not project_backend.feature.exists_current_feature_type(spec.type_slug):
            return None
        try:
            forced = os.environ.get("GHSCI_TILES_FORCE_REBUILD") == "1"
            # Reusing an existing archive is only sound while its contents are
            # provably unchanged, so its name carries a digest of exactly what
            # it is built from: the layer's rows (their input generations) plus
            # the plan constants. The name is the key: the file exists only if
            # it was built from these inputs, and a published archive is never
            # rewritten, so the immutable URL that names it stays true.
            # The same name in another generation is the same bytes, so a data
            # preparation that left a layer alone links its archive rather than
            # building it again. Any doubt — a key that cannot be computed,
            # GHSCI_TILES_FORCE_REBUILD=1 — builds under a name that is new,
            # never over an existing one.
            #
            # Key computed strictly BEFORE the export. If the inputs move
            # DURING the build, the archive is named for the pre-build state,
            # which no longer matches the serving state — so the next
            # materialize builds again. Naming it for a post-build key would
            # have the opposite (unsafe) failure: an archive newer than its
            # name, silently reused forever.
            inputs: dict[str, Any] | None = None
            try:
                inputs = _archive_inputs(project_backend, spec)
            except Exception:  # noqa: BLE001 - key failure must not skip
                _log.warning(
                    "archive-key computation failed for %s; rebuilding",
                    spec.type_slug,
                    exc_info=True,
                )
            revision = (
                canonical_digest(inputs)[:12]
                if inputs is not None and not forced
                else uuid4().hex[:12]
            )
            destination = generation_dir / archive_name(spec.type_slug, revision)
            rebuild = forced or not destination.is_file()
            if rebuild and not forced:
                built_before = published_elsewhere(generation_dir, destination.name)
                if built_before is not None:
                    try:
                        _durable_link(built_before, destination)
                        rebuild = False
                    except OSError:
                        _log.warning(
                            "could not link %s from another generation; rebuilding",
                            destination.name,
                            exc_info=True,
                        )
            if not rebuild:
                _log.info(
                    "PMTiles layer %s is current (inputs unchanged); skipping rebuild",
                    spec.type_slug,
                    extra={
                        "event": "pmtiles_build_skip",
                        "component": "pmtiles",
                        "type_slug": spec.type_slug,
                    },
                )
            if rebuild:
                export_s, build_s = _build_archive(
                    project_backend=project_backend,
                    spec=spec,
                    generation_dir=generation_dir,
                    executable=executable,
                    timeout_s=timeout_s,
                    revision=revision,
                )
                _log.info(
                    "PMTiles layer built",
                    extra=layer_log_extra(
                        spec=spec,
                        export_s=export_s,
                        build_s=build_s,
                        archive_bytes=destination.stat().st_size,
                    ),
                )
            asset = project_backend.file_asset.register_file_asset(
                source_id=None,
                ingestion_run_id=None,
                zone="serving",
                # One row per revision: the registry is first-write-wins on the
                # URI, so a rewritten path would keep describing its first build.
                storage_uri=destination.resolve().as_uri(),
                format="pmtiles",
                crs="EPSG:3857",
                sha256=sha256_file(destination),
                size_bytes=destination.stat().st_size,
                metadata_json={
                    "kind": "vector_tiles",
                    "type_slug": spec.type_slug,
                    # Travels WITH the archive: an immutable tile URL can be
                    # embedded anywhere, and ODbL credit has to go with it.
                    "attributions": attributions,
                    "data_generation": data_generation,
                    "minzoom": spec.minzoom,
                    "maxzoom": spec.maxzoom,
                    "detail_minzoom": spec.detail_minzoom,
                    "builder": "tippecanoe",
                    "revision": revision,
                    "inputs": inputs,
                },
            )
            # Last: readers move to this archive only once it is built AND
            # registered.
            _publish_revision(generation_dir, spec.type_slug, revision)
            return asset
        except Exception:
            _log.exception(
                "PMTiles materialization failed for project %s layer %s; "
                "dynamic MVT fallback remains available",
                project_backend.project_id,
                spec.type_slug,
            )
            return None

    with ThreadPoolExecutor(
        max_workers=max(1, len(specs)),
        thread_name_prefix="pmtiles-build",
        # Layer exports use the database too; this private pool must retain
        # the publisher's identity without copying its active connection.
        initializer=set_request_principal,
        initargs=(current_principal(),),
    ) as pool:
        results = list(pool.map(build_one, specs))
    _prune_old_generations(artifact_root / "tiles", current=data_generation)
    return [asset for asset in results if asset is not None]


__all__ = [
    "DEFAULT_TILE_BUILDS",
    "REVISION_RE",
    "FeaturePolicy",
    "TileBuildSpec",
    "TippecanoeUnavailableError",
    "archive_name",
    "layer_log_extra",
    "materialize_pmtiles",
    "published_archives",
    "scope_digest",
]
