"""Build-plane generation snapshots: the analytics lane's artifact.

A snapshot is the curated data of one map generation, written as columnar
files a query engine reads directly. It exists so that batch analysis — bench
runs, cross-engine parity, city comparison, the report phase when it lands —
stops competing with request serving for the transactional database. The store
remains the sole system of record; a snapshot is derived, disposable, and
rebuilt from it.

Deliberately NOT part of ``materialize_pmtiles``, though the two run from the
same orchestration hooks over the same generation. They differ in every way
that matters to failure handling: PMTiles shells out to tippecanoe with a
timeout and publishes each layer independently, while this is pure in-database
export where a partial result is worse than none.

Shape, and the reasons for it:

* **Geometry and values live in separate files.** A generation's geometry is
  fixed once its data-preparation phase published it, but the same generation
  can be re-run with different indicator results — which is exactly why baked
  PMTiles archives must always rebuild (see ``pmtiles.build_one``). Splitting
  them means the geometry files are genuinely safe to skip when present, and
  a values-only rerun rewrites only values.
* **The long tables are long, not pivoted.** Attribute keys and indicator
  slugs are open-ended, so a wide file would need columns discovered at write
  time and would change shape between generations of the same project.
* **``network`` is referenced, not copied.** Its geometry already lives in an
  immutable, content-addressed GeoParquet artifact; duplicating it per
  generation would multiply the largest file in the project for nothing.
* **The reporting scope is its own small file.** ``scope.parquet`` lists the
  unbuffered analysis region and the grid cells inside it (the features every
  public result surface reports on, ``indicators.reporting_scope``). The layers
  carry the buffer too, because indicators compute over it; a reader that
  reports, like the report phase, needs the scope without the database. It is
  written with the results, since that pass always rewrites, and absent for a
  project without an explicit analysis region.
* **Each layer file credits its data.** Beside ``geo``, its file metadata holds
  what the caller passes as ``layer_metadata``: the generation's credits
  (``catalog.attribution.credits_metadata``), so a layer file passed on carries
  the OpenStreetMap notice and the population dataset's DOI. The callers read
  them, not this module: the code that writes the snapshot is part of every
  indicator's code identity, and the registry is not.
* **The manifest is authoritative, and written last.** Its presence is the
  signal that a snapshot is complete: any failure aborts the pass without
  writing one, so a partial directory can never be mistaken for a snapshot.
  ``file_asset`` carries one discovery pointer per generation — the manifest —
  rather than a row per file, because per-file rows would dangle after a
  retention sweep and the reader is manifest-driven anyway.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from ghsci._hashing import sha256_file
from ghsci.spatial._publish import durable_replace
from ghsci.spatial.geoparquet import (
    PARQUET_COMPRESSION,
    PARQUET_COMPRESSION_LEVEL,
    PARQUET_ROW_GROUP_SIZE,
)
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.file_asset import FileAssetRow

_log = logging.getLogger("ghsci.spatial.snapshots")

#: Bumped when the on-disk shape changes in a way a reader must notice.
#: 2: ``scope.parquet``.
SNAPSHOT_SCHEMA_VERSION = 2

MANIFEST_NAME = "manifest.json"
OBSERVATIONS_NAME = "observations.parquet"
RESULTS_NAME = "indicator_results.parquet"
SCOPE_NAME = "scope.parquet"
#: The grains ``scope.parquet`` lists.
SCOPE_GRAINS = ("region", "grid_cell")

SnapshotPhase = Literal["geometry", "results"]


@dataclass(frozen=True)
class SnapshotLayerSpec:
    """A layer to write, and the observation to carry inline on it."""

    type_slug: str
    include_observation: str | None = None


#: The layers a snapshot carries. `network` is absent on purpose — see the
#: module docstring. These mirror the tile builds' layers minus that one, so a
#: snapshot covers what the map covers.
DEFAULT_SNAPSHOT_LAYERS: tuple[SnapshotLayerSpec, ...] = (
    SnapshotLayerSpec("region"),
    SnapshotLayerSpec("grid_cell", include_observation="population_total"),
    SnapshotLayerSpec("sample_point"),
)


def snapshots_root(artifact_root: Path) -> Path:
    """Where every generation's snapshot lives.

    A sibling of ``tiles/``, not a child: the PMTiles builder sweeps stale
    temporary files out of its own generation directory by glob, and sharing a
    directory would couple two builders' housekeeping for no benefit.
    """
    return artifact_root / "snapshots"


def _stage_path(directory: Path, name: str) -> Path:
    """A dotfile temp beside the destination — same filesystem, so the publish
    is a rename rather than a copy, and swept by name if we die first."""
    return directory / f".{name}.{uuid4().hex}"


def sweep_stale_temps(generation_dir: Path) -> None:
    for stale in generation_dir.glob(".*"):
        stale.unlink(missing_ok=True)


def prune_old_generations(
    artifact_root: Path, *, keep: int, protect: frozenset[str]
) -> list[str]:
    """Drop all but the newest ``keep`` snapshot generations.

    Snapshots are safe to prune in a way tile archives are not: an archive is
    reachable by an immutable one-year URL and is retained by its own
    existence, while a snapshot is addressed through its manifest by a batch
    reader that can always ask for the current generation. ``keep=0`` disables
    pruning, for a deployment that wants to keep history for longitudinal work.

    Ordering is by the manifest's ``created_at``, never by directory name:
    generation ids are UUIDs, and the fact that uuid7 happens to sort by time
    is an implementation detail of the id, not a promise of the layout.
    A directory with no readable manifest is a crashed build — it sorts oldest
    so it is pruned first, and it is never what ``keep`` preserves.
    """
    root = snapshots_root(artifact_root)
    if keep <= 0 or not root.is_dir():
        return []
    dated: list[tuple[str, Path]] = []
    for directory in root.iterdir():
        if not directory.is_dir() or directory.name in protect:
            continue
        try:
            created = str(
                json.loads((directory / MANIFEST_NAME).read_text())["created_at"]
            )
        except (OSError, ValueError, KeyError):
            created = ""  # unreadable/partial: oldest, pruned first
        dated.append((created, directory))
    dated.sort(key=lambda pair: pair[0])
    removed: list[str] = []
    for _, directory in dated[: max(0, len(dated) - keep)]:
        _rmtree(directory)
        removed.append(directory.name)
    return removed


def _rmtree(directory: Path) -> None:
    for child in sorted(directory.rglob("*"), reverse=True):
        if child.is_dir():
            child.rmdir()
        else:
            child.unlink(missing_ok=True)
    directory.rmdir()


def _write(directory: Path, name: str, export: Any) -> dict[str, Any]:
    """Export to a staged temp, publish it atomically, describe what landed."""
    staged = _stage_path(directory, name)
    started = time.perf_counter()
    try:
        export(staged)
        destination = directory / name
        size = staged.stat().st_size
        digest = sha256_file(staged)
        durable_replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)
    return {
        "rows": None,
        "sha256": digest,
        "size_bytes": size,
        "seconds": round(time.perf_counter() - started, 3),
    }


def _scope_table(project_backend: ProjectBackend) -> Any:
    """The reporting scope as a table (``feature_id``, ``type_slug``), or None
    when the project has no explicit analysis region (then no scope is
    narrower than the layers)."""
    import pyarrow as pa

    # Deferred: ghsci.indicators imports the storage adapters, which import
    # this module.
    from ghsci.indicators.reporting_scope import reporting_scope_feature_ids

    ids: list[str] = []
    grains: list[str] = []
    for grain in SCOPE_GRAINS:
        scope = reporting_scope_feature_ids(project_backend, grain)
        if scope is None:
            return None
        members = sorted(str(feature_id) for feature_id in scope)
        ids += members
        grains += [grain] * len(members)
    return pa.table({"feature_id": ids, "type_slug": grains})


def _network_reference(project_backend: ProjectBackend) -> dict[str, Any] | None:
    """The network sentinel's artifact pointers, or None if it has none."""
    features = project_backend.feature.list_current_features(
        feature_type_slug="network", limit=1
    )
    if not features:
        return None
    attrs = dict(features[0].attributes_json or {})
    paths = {
        key: attrs.get(key)
        for key in ("nodes_path", "edges_path", "target_crs", "artifact_sha256")
    }
    return paths if paths.get("edges_path") else None


def materialize_generation_snapshots(
    *,
    project_backend: ProjectBackend,
    artifact_root: Path,
    data_generation: str,
    phase: SnapshotPhase,
    layers: tuple[SnapshotLayerSpec, ...] = DEFAULT_SNAPSHOT_LAYERS,
    retention: int = 2,
    layer_metadata: Mapping[str, str] | None = None,
) -> list[FileAssetRow]:
    """Write one phase of a generation's snapshot; publish the manifest.

    ``phase="geometry"`` writes the per-layer files, each with
    ``layer_metadata`` beside its ``geo`` key, and skips any already present
    (a generation's geometry does not change once published).
    ``phase="results"`` rewrites the long tables unconditionally, because the
    same generation can be recomputed with different values.

    All-or-nothing: an exception anywhere aborts before the manifest is
    written, so an incomplete directory is never mistaken for a snapshot. The
    caller treats a raised error as an optional-task failure — the run is not
    failed by it — but the absence of a manifest is loud at read time, which
    is the property that matters.
    """
    generation_dir = snapshots_root(artifact_root) / data_generation
    generation_dir.mkdir(parents=True, exist_ok=True)
    sweep_stale_temps(generation_dir)

    manifest_path = generation_dir / MANIFEST_NAME
    files: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            files = dict(json.loads(manifest_path.read_text()).get("files", {}))
        except ValueError:
            files = {}

    if phase == "geometry":
        for spec in layers:
            name = f"{spec.type_slug}.parquet"
            if (generation_dir / name).is_file():
                continue
            if not project_backend.feature.exists_current_feature_type(spec.type_slug):
                continue
            files[name] = _write(
                generation_dir,
                name,
                lambda staged, spec=spec: (
                    project_backend.feature.export_layer_geoparquet(
                        type_slug=spec.type_slug,
                        output_path=staged,
                        include_observation=spec.include_observation,
                        file_metadata=layer_metadata,
                    )
                ),
            )
    else:
        files[OBSERVATIONS_NAME] = _write(
            generation_dir,
            OBSERVATIONS_NAME,
            lambda staged: (
                project_backend.observation.export_current_observations_parquet(
                    output_path=staged
                )
            ),
        )
        files[RESULTS_NAME] = _write(
            generation_dir,
            RESULTS_NAME,
            lambda staged: (
                project_backend.indicator_result.export_current_results_parquet(
                    output_path=staged
                )
            ),
        )
        scope = _scope_table(project_backend)
        if scope is not None:
            import pyarrow.parquet as pq

            files[SCOPE_NAME] = _write(
                generation_dir,
                SCOPE_NAME,
                lambda staged: pq.write_table(
                    scope,
                    staged,
                    compression=PARQUET_COMPRESSION,
                    compression_level=PARQUET_COMPRESSION_LEVEL,
                    row_group_size=PARQUET_ROW_GROUP_SIZE,
                ),
            )

    manifest = {
        "snapshot_schema_version": SNAPSHOT_SCHEMA_VERSION,
        "data_generation": data_generation,
        "project_id": str(project_backend.project_id),
        # Written from the filesystem's clock rather than passed in, so a
        # manifest is self-dating even when a caller forgets to.
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "geometry_encoding": "WKB",
        "files": files,
        "network": _network_reference(project_backend),
    }
    staged_manifest = _stage_path(generation_dir, MANIFEST_NAME)
    staged_manifest.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    durable_replace(staged_manifest, manifest_path)

    _log.info(
        "generation snapshot written",
        extra={
            "event": "generation_snapshot_built",
            "component": "snapshots",
            "operation": phase,
            "duration_ms": round(
                sum(float(f.get("seconds") or 0.0) for f in files.values()) * 1000
            ),
            "output_bytes": sum(int(f.get("size_bytes") or 0) for f in files.values()),
        },
    )

    pruned = prune_old_generations(
        artifact_root, keep=retention, protect=frozenset({data_generation})
    )
    if pruned:
        _log.info(
            "pruned %d superseded generation snapshot(s)",
            len(pruned),
            extra={"event": "generation_snapshot_pruned", "component": "snapshots"},
        )

    asset = project_backend.file_asset.register_file_asset(
        source_id=None,
        ingestion_run_id=None,
        zone="serving",
        storage_uri=manifest_path.resolve().as_uri(),
        format="json",
        crs="EPSG:4326",
        sha256=sha256_file(manifest_path),
        size_bytes=manifest_path.stat().st_size,
        metadata_json={
            "kind": "generation_snapshot_manifest",
            "data_generation": data_generation,
            "builder": "snapshots",
        },
    )
    return [asset]


__all__ = [
    "DEFAULT_SNAPSHOT_LAYERS",
    "MANIFEST_NAME",
    "OBSERVATIONS_NAME",
    "RESULTS_NAME",
    "SCOPE_GRAINS",
    "SCOPE_NAME",
    "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotLayerSpec",
    "SnapshotPhase",
    "materialize_generation_snapshots",
    "prune_old_generations",
    "snapshots_root",
]
