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
from dataclasses import dataclass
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


FeaturePolicy = Literal["pyramid", "adaptive_drop", "drop_densest"]
"""How a layer meets tippecanoe's per-tile budget.

The contract is: tiles are COMPLETE wherever they fit the budget, and degrade
by REPRESENTATION — never by silently deleting analytical rows — where they
don't. Analytical readouts (choropleth values, stats, KPIs) always come from
the values API and ``choropleth_stats``, never from tile contents, so tile
degradation is visual-only. Every feature an archive DOES contain carries its
real ``id`` property, so hover resolves identically at every zoom.

``pyramid`` — polygon grids. An unbounded grid cannot be fixed by tippecanoe
flags alone: coalescing merges features but keeps their vertices (measured on
Rome, 268,270 cells: the z7 tile bottoms out at 3.4 MB against any budget), and
dropping cells tears holes in a choropleth. Instead the build aggregates cells
into ~4-screen-pixel blocks per overview zoom (raster-overview equivalent;
union geometry, one member's real id, averaged observation) and switches to
native cells from ``PYRAMID_NATIVE_Z`` where every tile fits naturally.
Measured on Rome: worst tile 7.4 MB → 656 KB, z12+ byte-identical to a
no-limits build, archive 79 → 38 MB.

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

PYRAMID_DIVISOR = 128
"""Overview blocks per tile side: block ≈ 4 px at 512 px render, every zoom."""

PYRAMID_NATIVE_Z = 12
"""First zoom served from native (unaggregated) features.

City-size independent: at z12 a tile spans ~7.7 km, so a 100 m grid puts
≈3.7k cells in the worst tile (~330 KB) no matter how large the region is.
"""

MAX_CONCURRENT_LAYER_BUILDS = 2
"""How many layers build at once.

Each in-flight layer holds a DuckDB export AND a tippecanoe process, and on a
metro region that is gigabytes apiece. The build already shares a machine with
the indicator computation that started it, so three simultaneous peaks buy a
little wall-clock at a real memory cost — London's indicator worker died at
13.4 GB with swap exhausted. Two keeps most of the overlap. Raise it only with
measured headroom.
"""

PYRAMID_STAGE_WORKERS = 3
"""How many tippecanoe stages of one pyramid layer run at once.

The stages (one per overview zoom, plus native) are independent and lopsided:
the native stage and the finest zooms carry the work, and a coarse zoom takes
about 0.1 s. On London's baked grid, tippecanoe plus tile-join took 18.9 s one
stage at a time, 12.1 s with two, 10.0 s with three and 14.2 s with four,
because tippecanoe already threads each stage."""

_WORLD_MERCATOR_M = 40_075_016.686


def pyramid_block_m(zoom: int) -> float:
    """Side of the aggregation block for one overview zoom, in EPSG:3857 m."""
    return _WORLD_MERCATOR_M / (1 << zoom) / PYRAMID_DIVISOR


@dataclass(frozen=True)
class TileBuildSpec:
    type_slug: str
    minzoom: int
    maxzoom: int
    include_observation: str | None = None
    bake_indicators: bool = False
    """Bake this layer's current baseline indicator values onto its features as
    tile attributes, so the choropleth paints from ``["get", slug]`` rather than
    MapLibre feature-state.

    Measured on London (365,175 grid cells), identical tiles and zoom sequence:
    a zoom run costs 946 ms with zero feature-state keys against 7,892 ms with
    one key per cell, and 0 freeze-frames against 28 — every state change
    rebuilds per-vertex paint arrays on every cached tile (maplibre-gl-js#6633).

    All metrics ride in ONE build, not one archive each: 13 baked columns
    measured at 7.8 s of tippecanoe against 5.6 s for a single one, with a
    473 KB worst tile against the 500 KB budget."""
    feature_policy: FeaturePolicy = "adaptive_drop"
    max_tile_bytes: int = 1_250_000
    """Uncompressed per-tile budget for ``adaptive_drop`` (~350-500 KB gzipped
    on the wire). ``pyramid`` is bounded by construction and ignores it."""


DEFAULT_TILE_BUILDS = (
    TileBuildSpec(
        "grid_cell",
        minzoom=0,
        maxzoom=14,
        include_observation="population_total",
        bake_indicators=True,
        feature_policy="pyramid",
    ),
    TileBuildSpec("network", minzoom=0, maxzoom=14, feature_policy="drop_densest"),
    TileBuildSpec(
        "sample_point", minzoom=0, maxzoom=14, feature_policy="adaptive_drop"
    ),
)


#: Hard feature ceiling for a DYNAMICALLY generated tile.
#:
#: The archive path meets its budget through tippecanoe (`--maximum-tile-bytes`
#: for points, the pyramid for the grid). The dynamic fallback has no such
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


#: Layers whose overview zooms aggregate rather than thin, keyed by type slug.
#: Derived from the build specs so the dynamic path cannot drift from the
#: archive it stands in for.
PYRAMID_LAYERS = frozenset(
    spec.type_slug for spec in DEFAULT_TILE_BUILDS if spec.feature_policy == "pyramid"
)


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
    zoom_range: tuple[int, int] | None = None,
) -> list[str]:
    minzoom, maxzoom = (
        zoom_range
        if zoom_range is not None
        else (
            spec.minzoom,
            spec.maxzoom,
        )
    )
    command = [
        executable,
        "--force",
        f"--output={output}",
        f"--layer={spec.type_slug}",
        f"--minimum-zoom={minzoom}",
        f"--maximum-zoom={maxzoom}",
        "--read-parallel",
        "--generate-ids",
    ]
    if spec.feature_policy == "drop_densest":
        command.extend(
            [
                "--drop-densest-as-needed",
                "--extend-zooms-if-still-dropping",
            ]
        )
    elif spec.feature_policy == "adaptive_drop":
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
    else:  # pyramid: every stage's input is already sized to fit
        command.extend(
            [
                "--no-feature-limit",
                "--no-tile-size-limit",
                "--drop-rate=1",
                # By default tippecanoe folds polygons smaller than a pixel into
                # squares standing for their summed area, and a lone one is
                # dropped. A city is a few pixels at low zooms, so that deleted
                # a whole block: one per zoom at z0, z1, z6, z7 on Las Palmas,
                # at z5-z7 on Rome. The dynamic route serves every block, and
                # the archive must agree with it.
                "--no-tiny-polygon-reduction",
                "--detect-shared-borders",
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


#: Bumped when the tile plan itself changes shape (zoom pyramid, budgets,
#: encoding), or what a baked value means, in a way that must invalidate
#: existing archives even though their inputs are unchanged.
#: 2: baked values stop at the reporting scope.
#: 3: overview blocks smaller than a pixel stay in the archive.
#: 4: an overview block of a count shows its busiest cell.
_BAKE_PLAN_VERSION = 4


def layer_inputs(
    project_backend: Any, type_slug: str, include_observation: str | None
) -> dict[str, Any]:
    """The identity of one layer's exported rows: its features' input
    generation and, when it carries one, its observation's. Each moves on every
    write to those rows and on nothing else, so two data generations with equal
    inputs export the same layer. Shared by the archives and the snapshot's
    layer files."""
    return {
        "features": project_backend.feature.digest_current_features(
            feature_type_slug=type_slug
        ),
        "observation": (
            [
                include_observation,
                project_backend.observation.digest_current_observations(
                    attribute_key=include_observation, feature_type_slug=type_slug
                ),
            ]
            if include_observation is not None
            else None
        ),
    }


def _archive_inputs(
    project_backend: Any, spec: TileBuildSpec, baked: tuple[str, ...]
) -> dict[str, Any]:
    """Everything an archive's contents depend on, as a comparable dict. Its
    digest is the archive's revision, so its name.

    ``features`` and ``observation`` are the layer's rows (``layer_inputs``):
    a new data generation whose layer did not change names the archive another
    generation already built, and takes it (``published_elsewhere``).
    ``result_sets`` is the exact serving identity ``/values`` reads (current
    succeeded baseline sets per slug), so key equality proves an existing
    archive still agrees with ``/values`` — the guarantee the unconditional
    rebuild used to buy with a ~50 s tippecanoe pass per indicator-only rerun.
    Baked values stop at the reporting scope, hence ``scope``: the analysis
    region and the containment edges that put features inside it.
    """
    feature = project_backend.feature
    inputs: dict[str, Any] = {
        "plan_version": _BAKE_PLAN_VERSION,
        "pyramid_native_z": PYRAMID_NATIVE_Z,
        "pyramid_divisor": PYRAMID_DIVISOR,
        "minzoom": spec.minzoom,
        "maxzoom": spec.maxzoom,
        "max_tile_bytes": spec.max_tile_bytes,
        "feature_policy": spec.feature_policy,
        **layer_inputs(project_backend, spec.type_slug, spec.include_observation),
        "baked_slugs": sorted(baked),
        "result_sets": feature.baked_result_set_ids(baked),
    }
    if baked:
        inputs["scope"] = scope_digest(project_backend, spec.type_slug)
    return inputs


def scope_digest(project_backend: Any, grain: str) -> str:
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
"""A baked archive's revision: 12 hex digits, a digest of what it was built from."""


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

    A baked layer's pointer (``<slug>.revision``) says which of its revisions is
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
    tile_join: str | None,
    timeout_s: int,
    baked: tuple[str, ...] = (),
    revision: str | None = None,
) -> tuple[float, float]:
    """Build ``generation_dir/archive_name(slug, revision)``; returns
    (export_s, build_s).

    ``baked`` names indicator slugs to carry as tile attributes. Every export
    in this function must receive the SAME set: the pyramid stitches per-zoom
    aggregate archives to the native one with tile-join, and a zoom whose
    attributes disagree with its neighbours paints blank on the way past.

    Baked values stop at the reporting scope, the same cells ``/values``
    serves: indicators compute over the buffered region, and a value baked
    outside it would paint cells the legend never classified.
    """
    # Deferred: ghsci.indicators imports the storage adapters, which import
    # this module.
    from ghsci.indicators.reporting_scope import reporting_scope_feature_ids

    scope = (
        reporting_scope_feature_ids(project_backend, spec.type_slug) if baked else None
    )
    destination = generation_dir / archive_name(spec.type_slug, revision)
    temporaries: list[Path] = []

    def staged(suffix: str) -> Path:
        path = generation_dir / f".{spec.type_slug}-{uuid4().hex}{suffix}"
        temporaries.append(path)
        return path

    export_s = 0.0
    build_s = 0.0
    try:
        if spec.feature_policy == "pyramid":
            if tile_join is None:
                raise TippecanoeUnavailableError(
                    "tile-join executable not found next to tippecanoe"
                )
            # Finest first: each overview level is built from the one below.
            zooms = range(
                min(PYRAMID_NATIVE_Z, spec.maxzoom + 1) - 1, spec.minzoom - 1, -1
            )
            overviews = [
                (staged(f".z{z}.fgb"), staged(f".z{z}.pmtiles"), (z, z), f"z{z}")
                for z in zooms
            ]
            started = time.perf_counter()
            if overviews:
                project_backend.feature.export_layer_overviews_flatgeobuf(
                    type_slug=spec.type_slug,
                    finest_block_m=pyramid_block_m(zooms[0]),
                    output_paths=[source for source, _, _, _ in overviews],
                    include_observation=spec.include_observation,
                    include_indicators=baked,
                    indicator_scope=scope,
                )
            natives = []
            if spec.maxzoom >= PYRAMID_NATIVE_Z:
                source = staged(".native.fgb")
                project_backend.feature.export_layer_flatgeobuf(
                    type_slug=spec.type_slug,
                    output_path=source,
                    include_observation=spec.include_observation,
                    include_indicators=baked,
                    indicator_scope=scope,
                )
                natives.append(
                    (
                        source,
                        staged(".native.pmtiles"),
                        (max(spec.minzoom, PYRAMID_NATIVE_Z), spec.maxzoom),
                        "native",
                    )
                )
            export_s = time.perf_counter() - started

            def build(stage: tuple[Path, Path, tuple[int, int], str]) -> None:
                source, part, zoom_range, name = stage
                _run_build_tool(
                    _tippecanoe_command(
                        executable=executable,
                        source=source,
                        output=part,
                        spec=spec,
                        zoom_range=zoom_range,
                    ),
                    timeout_s=timeout_s,
                    label=f"{spec.type_slug} {name}",
                )

            started = time.perf_counter()
            # The longest stages first (native, then the finest overviews), so
            # they start first and the short ones fill in around them.
            with ThreadPoolExecutor(
                max_workers=PYRAMID_STAGE_WORKERS,
                thread_name_prefix="pmtiles-pyramid",
            ) as pool:
                list(pool.map(build, natives + overviews))
            # Coarsest zoom first, native last, the order tile-join always had.
            parts = [part for _, part, _, _ in reversed(overviews)]
            parts += [part for _, part, _, _ in natives]
            joined = staged(".joined.pmtiles")
            _run_build_tool(
                [tile_join, "--force", "--no-tile-size-limit", f"--output={joined}"]
                + [str(part) for part in parts],
                timeout_s=timeout_s,
                label=f"{spec.type_slug} tile-join",
            )
            build_s = time.perf_counter() - started
            _durable_replace(joined, destination)
        else:
            source = staged(".fgb")
            started = time.perf_counter()
            project_backend.feature.export_layer_flatgeobuf(
                type_slug=spec.type_slug,
                output_path=source,
                include_observation=spec.include_observation,
                include_indicators=baked,
                indicator_scope=scope,
            )
            export_s = time.perf_counter() - started
            temporary = staged(".pmtiles")
            started = time.perf_counter()
            _run_build_tool(
                _tippecanoe_command(
                    executable=executable,
                    source=source,
                    output=temporary,
                    spec=spec,
                ),
                timeout_s=timeout_s,
                label=spec.type_slug,
            )
            build_s = time.perf_counter() - started
            _durable_replace(temporary, destination)
    finally:
        for temporary in temporaries:
            temporary.unlink(missing_ok=True)
    return export_s, build_s


#: Ceiling on how many indicator columns get baked into one layer.
#: Measured on London: 13 columns produced a 473 KB worst tile against the
#: 500 KB budget, so there is not much headroom left above this. Exceeding
#: it is logged, never silent; a metric left out paints from the dynamic
#: route (`?indicator=`, ADR 0015) instead.
MAX_BAKED_INDICATORS = 24


def _bake_order(slugs: tuple[str, ...]) -> tuple[str, ...]:
    """``slugs`` in the order the indicator picker lists their metrics (topic, then
    label), so the cap leaves out the ones furthest down it rather than whichever
    sort last by name; a slug no published metric shows comes after them, by name."""
    import ghsci.indicators.builtins  # noqa: F401 - the catalog the metrics are over
    from ghsci.indicators.metrics import published_metrics

    rank: dict[str, int] = {}
    for metric in published_metrics():
        for grain in metric.grains:
            rank.setdefault(grain.slug, len(rank))
    return tuple(sorted(slugs, key=lambda slug: (rank.get(slug, len(rank)), slug)))


def bakeable_slugs(project_backend: Any, spec: TileBuildSpec) -> tuple[str, ...]:
    """Which indicator slugs to bake onto this layer: every bakeable one up to
    :data:`MAX_BAKED_INDICATORS`, in the picker's order (:func:`_bake_order`).

    ``()`` means the project has computed none — a real and common state, and
    the archive's manifest publishes it as fact under ``baked_indicators``.

    Which is why a failure to FIND OUT must never collapse to the same value.
    This function used to answer ``()`` on any exception, reasoning that the
    layer would "keep the feature-state path, which still works, only slower".
    It does not still work: below a pyramid layer's ``native_min_zoom`` the
    tiles carry aggregate BLOCKS labelled with one member cell's id, so a
    per-cell feature-state choropleth paints one cell's value across a whole
    block. On 2026-09-11 a discovery query was cancelled after hanging, this
    swallowed it, and the run published an archive whose manifest stated the
    project had no bakeable indicators. The map looked plausible and was wrong.

    The sibling handlers in this module degrade toward more work (a rebuild) or
    a visibly dropped layer. This one degraded toward a false claim, so it no
    longer handles the error at all: the caller drops the layer, dynamic tiles
    serve it, and the next run bakes it properly.
    """
    if not spec.bake_indicators:
        return ()
    slugs = _bake_order(project_backend.feature.baked_indicator_slugs(spec.type_slug))
    if len(slugs) > MAX_BAKED_INDICATORS:
        _log.warning(
            "layer %s has %d bakeable indicators; baking the first %d in the "
            "picker's order (the rest paint from dynamic tiles)",
            spec.type_slug,
            len(slugs),
            MAX_BAKED_INDICATORS,
        )
        slugs = slugs[:MAX_BAKED_INDICATORS]
    if slugs:
        _log.info(
            "baking %d indicator attribute(s) into %s tiles",
            len(slugs),
            spec.type_slug,
            extra={"event": "pmtiles_bake_indicators", "component": "pmtiles"},
        )
    return slugs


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

    Up to ``MAX_CONCURRENT_LAYER_BUILDS`` layers build at once (subprocesses
    overlap; DuckDB exports serialize on the backend's connection). A failure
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
    tile_join = shutil.which("tile-join") or shutil.which(
        str(Path(executable).with_name("tile-join"))
    )

    generation_dir = artifact_root / "tiles" / data_generation
    generation_dir.mkdir(parents=True, exist_ok=True)
    _sweep_stale_temps(generation_dir)

    def build_one(spec: TileBuildSpec) -> FileAssetRow | None:
        if not project_backend.feature.exists_current_feature_type(spec.type_slug):
            return None
        try:
            # Inside the per-layer handler on purpose: `bakeable_slugs` raises
            # rather than guessing, and one layer's discovery failure must cost
            # that layer, not every archive in the build.
            baked = bakeable_slugs(project_backend, spec)
            forced = os.environ.get("GHSCI_TILES_FORCE_REBUILD") == "1"
            # Reusing an existing archive is only sound while its contents are
            # provably unchanged, so its name carries a digest of exactly what
            # it is built from: the layer's rows (their input generations) and,
            # for a BAKED archive, what /values serves (current result_set ids
            # per baked slug), plus the plan constants. The name is the key:
            # the file exists only if it was built from these inputs, which
            # keeps the tiles-never-disagree-with-/values guarantee WITHOUT the
            # unconditional tippecanoe pass (~50 s on London) every
            # indicator-only rerun used to pay — and a published archive is
            # never rewritten, so the immutable URL that names it stays true.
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
            bake_inputs: dict[str, Any] | None = None
            try:
                bake_inputs = _archive_inputs(project_backend, spec, baked)
            except Exception:  # noqa: BLE001 - key failure must not skip
                _log.warning(
                    "archive-key computation failed for %s; rebuilding",
                    spec.type_slug,
                    exc_info=True,
                )
            revision = (
                canonical_digest(bake_inputs)[:12]
                if bake_inputs is not None and not forced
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
                        "event": "pmtiles_bake_skip",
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
                    tile_join=tile_join,
                    timeout_s=timeout_s,
                    baked=baked,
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
                    "builder": "tippecanoe",
                    # What THIS archive carries, recorded at build time. The
                    # database can gain results after a generation is built, so
                    # re-deriving the list at read time would advertise
                    # attributes these tiles do not contain — and the layer
                    # would paint blank instead of falling back.
                    "baked_indicators": list(baked),
                    "revision": revision,
                    "bake_inputs": bake_inputs,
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
        max_workers=max(1, min(MAX_CONCURRENT_LAYER_BUILDS, len(specs))),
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
    "MAX_CONCURRENT_LAYER_BUILDS",
    "PYRAMID_DIVISOR",
    "PYRAMID_NATIVE_Z",
    "REVISION_RE",
    "FeaturePolicy",
    "TileBuildSpec",
    "TippecanoeUnavailableError",
    "archive_name",
    "layer_inputs",
    "layer_log_extra",
    "materialize_pmtiles",
    "published_archives",
    "pyramid_block_m",
    "scope_digest",
]
