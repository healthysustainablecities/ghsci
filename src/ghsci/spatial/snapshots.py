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
  can be re-run with different indicator results. Splitting them means a
  values-only rerun rewrites only values.
* **Each file records what it was written from** (``identity`` in its
  manifest entry): a layer, its rows' input generations and its credits; the
  results, the current result sets' ids (a set's values never change once it
  succeeded, and the file names them). A file whose identity is unchanged is
  not written again — in this generation it is kept, and from another it is
  hard-linked (``_publish.durable_link``), so a data preparation that left a
  layer alone, or a report phase following the indicator run's own pass,
  exports nothing. ``observations.parquet`` has no identity (the store keeps
  none across every attribute) and is rewritten each results pass. The entry
  of a file that had to leave a grid layer out names it (``missing_layers``).
* **The long tables are long, not pivoted.** Attribute keys and indicator
  slugs are open-ended, so a wide file would need columns discovered at write
  time and would change shape between generations of the same project.
* **The per-point results are one wide file.** ``sample_point_results.parquet``
  holds ``feature_id``, ``grid_id`` (the point's grid cell, its stored
  containment edge: the cell ``grid_sample_point_count`` counts it in) and one
  ``double`` column per sample-grain slug of the run, its file metadata naming each column's result set. Those values are
  compute intermediates, never stored as rows (``indicators._ephemeral``), so
  the run hands over what it holds (:func:`sample_point_results`) and this file
  is the only place they outlive it. Wide, unlike the long tables, because it is
  one run's and joins the ``sample_point`` layer by ``feature_id``. A column the
  run did not compute (its set was reused) is copied from the file that holds
  that set; if none does, the file is not written and its entry says why
  (``missing_reason``).
* **``network`` is referenced, not copied.** Its geometry already lives in an
  immutable, content-addressed GeoParquet artifact; duplicating it per
  generation would multiply the largest file in the project for nothing.
* **The reporting scope is its own small file.** ``scope.parquet`` lists the
  unbuffered analysis region and the grid cells inside it (the features every
  public result surface reports on, ``spatial.reporting_scope``). The layers
  carry the buffer too, because indicators compute over it; a reader that
  reports, like the report phase, needs the scope without the database. It is
  written with the results, and absent for a project without an explicit
  analysis region.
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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, get_args
from uuid import uuid4

from ghsci._hashing import sha256_file, tagged_digest
from ghsci.domain import NetworkProfile
from ghsci.loaders.builtins._custom_area_file import FILE_OVERLAPS_ATTRIBUTE
from ghsci.spatial._publish import durable_link, durable_replace
from ghsci.spatial.geoparquet import (
    PARQUET_COMPRESSION,
    PARQUET_COMPRESSION_LEVEL,
    PARQUET_ROW_GROUP_SIZE,
)
from ghsci.spatial.reporting_scope import reporting_scope_feature_ids
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.ids import FeatureId, ScenarioId
from ghsci.storage.interfaces.backend import ProjectBackend
from ghsci.storage.interfaces.file_asset import FileAssetRow
from ghsci.storage.interfaces.indicator_result import IndicatorResultSetRow

if TYPE_CHECKING:
    import pyarrow as pa

_log = logging.getLogger("ghsci.spatial.snapshots")

#: Bumped when the on-disk shape changes in a way a reader must notice.
#: 2: ``scope.parquet``.
SNAPSHOT_SCHEMA_VERSION = 2

MANIFEST_NAME = "manifest.json"
OBSERVATIONS_NAME = "observations.parquet"
RESULTS_NAME = "indicator_results.parquet"
SCOPE_NAME = "scope.parquet"
SAMPLE_POINT_RESULTS_NAME = "sample_point_results.parquet"
#: The grains ``scope.parquet`` lists.
SCOPE_GRAINS = ("region", "grid_cell")

SnapshotPhase = Literal["geometry", "results"]


@dataclass(frozen=True)
class SamplePointResults:
    """A run's sample-grain results for ``sample_point_results.parquet``.

    ``result_sets`` is slug → result-set id for every sample-grain set the run
    published; ``held`` is ``feature_id`` plus a column for each of those whose
    values the run holds. The rest were reused and are copied from a file."""

    result_sets: Mapping[str, str]
    held: pa.Table


def sample_point_results(
    result_sets: Mapping[str, Any],
    held: Mapping[str, Mapping[Any, float | None]],
) -> SamplePointResults:
    """``result_sets`` (slug → id) and the values the run holds (id → values)
    as columns, before the run lets the values go."""
    import pyarrow as pa

    ids = {slug: str(set_id) for slug, set_id in result_sets.items()}
    columns = {slug: held[i] for slug, i in sorted(ids.items()) if i in held}
    features = list(dict.fromkeys(f for values in columns.values() for f in values))
    arrays: dict[str, Any] = {
        "feature_id": pa.array([str(f) for f in features], pa.string())
    }
    for slug, values in columns.items():
        # Sibling producers key the same feature objects in the same order, so
        # the list compare is an identity check; otherwise align by key.
        arrays[slug] = pa.array(
            list(values.values())
            if list(values) == features
            else [values.get(f) for f in features],
            pa.float64(),
        )
    return SamplePointResults(result_sets=ids, held=pa.table(arrays))


@dataclass(frozen=True)
class SnapshotLayerSpec:
    """A layer to write, and the grid layer and feature attributes to carry
    inline on it."""

    type_slug: str
    include_grid_layer: str | None = None
    include_attributes: tuple[str, ...] = ()


#: The layers a snapshot carries. `network` is absent on purpose — see the
#: module docstring. These mirror the tile builds' layers minus that one, so a
#: snapshot covers what the map covers.
DEFAULT_SNAPSHOT_LAYERS: tuple[SnapshotLayerSpec, ...] = (
    SnapshotLayerSpec("region"),
    SnapshotLayerSpec("grid_cell", include_grid_layer="population_total"),
    SnapshotLayerSpec("sample_point"),
    # whether the file's areas overlap (``FILE_OVERLAPS_ATTRIBUTE``) decides how
    # the report draws them (filled, or outlines only)
    SnapshotLayerSpec("custom_area", include_attributes=(FILE_OVERLAPS_ATTRIBUTE,)),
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


def _write(
    directory: Path, name: str, export: Any, identity: str | None = None
) -> dict[str, Any]:
    """Export to a staged temp, publish it atomically, describe what landed
    (with the ``identity`` it was written from, when it has one)."""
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
        **({"identity": identity} if identity is not None else {}),
    }


def _export_layer(
    project_backend: ProjectBackend,
    spec: SnapshotLayerSpec,
    output: Path,
    *,
    values: Mapping[FeatureId, float | None] | None,
    layer_metadata: Mapping[str, str] | None,
) -> None:
    """The layer's GeoParquet, with ``values`` as the column of its grid layer."""

    def export(path: Path) -> None:
        project_backend.feature.export_layer_geoparquet(
            type_slug=spec.type_slug,
            output_path=path,
            include_attributes=spec.include_attributes,
            file_metadata=layer_metadata,
        )

    if spec.include_grid_layer is None or values is None:
        export(output)
        return
    from ghsci.storage.duckdb.geoparquet import add_value_column

    plain = output.with_name(f"{output.name}.plain")
    try:
        export(plain)
        add_value_column(
            plain,
            column=spec.include_grid_layer,
            values=values,
            output_path=output,
            file_metadata=layer_metadata,
        )
    finally:
        plain.unlink(missing_ok=True)


def _grid_layer_values(
    project_backend: ProjectBackend, key: str | None
) -> dict[FeatureId, float | None] | None:
    if key is None:
        return None
    try:
        return project_backend.grid_layers.values(key)
    except GridLayerUnavailable as exc:
        _log.warning("left out of the snapshot: %s", exc)
        return None


def _export_rows_and_layers(
    output: Path,
    export_rows: Callable[..., None],
    layers: Mapping[str, Callable[[], pa.Table]],
) -> list[str]:
    """The file ``export_rows`` writes, then each of ``layers`` as a row group. Returns
    the names of those left out: missing, damaged, or not of the current grid."""
    if not layers:
        export_rows(output_path=output)
        return []
    import pyarrow as pa
    import pyarrow.parquet as pq

    missing: list[str] = []
    # Parquet cannot be appended to: the rows are copied.
    rows = output.with_name(f"{output.name}.rows")
    try:
        export_rows(output_path=rows)
        with pq.ParquetFile(rows) as source:
            # DuckDB declares a column without nulls NOT NULL; a layer may have some.
            schema = pa.schema([f.with_nullable(True) for f in source.schema_arrow])
            with pq.ParquetWriter(
                output,
                schema,
                compression=PARQUET_COMPRESSION,
                compression_level=PARQUET_COMPRESSION_LEVEL,
            ) as writer:
                for group in range(source.num_row_groups):
                    writer.write_table(source.read_row_group(group).cast(schema))
                for name, read in layers.items():
                    try:
                        table = read()
                    except GridLayerUnavailable as exc:
                        _log.warning("left out of the snapshot: %s", exc)
                        missing.append(name)
                        continue
                    writer.write_table(table)
    finally:
        rows.unlink(missing_ok=True)
    return missing


def result_name(slug: str, network_mode: str | None) -> str:
    """How ``missing_layers`` names a result of the grid."""
    return f"{slug} ({network_mode})"


def _scope_table(project_backend: ProjectBackend) -> Any:
    """The reporting scope as a table (``feature_id``, ``type_slug``), or None
    when the project has no explicit analysis region (then no scope is
    narrower than the layers)."""
    import pyarrow as pa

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


def published_result_sets(
    project_backend: ProjectBackend, scenario_id: ScenarioId | None = None
) -> list[IndicatorResultSetRow]:
    """The published result set of every slug, of the baseline or of a scenario, for
    every travel mode and the mode-less ones (the adapters match the mode
    ``IS NOT DISTINCT FROM``). The layer of one on the grid may be gone
    (``GridLayers.readable``)."""
    sets = project_backend.indicator_result
    return [
        result_set
        for mode in (*get_args(NetworkProfile), None)
        for result_set in sets.current_succeeded_sets_by_slug(
            network_mode=mode, scenario_id=scenario_id
        ).values()
    ]


def _results_identity(result_sets: Iterable[IndicatorResultSetRow]) -> str:
    """What ``indicator_results.parquet`` is written from: the current baseline
    result sets of every travel mode (the file holds them all). A set's values
    never change once it succeeded, and the file carries its id, so the ids
    are the file."""
    ids = sorted(str(result_set.id) for result_set in result_sets)
    # Only the result export changed. Never reuse a pre-flag file for these ids.
    return tagged_digest(
        "snapshot_results", SNAPSHOT_SCHEMA_VERSION, "quality_flag", ids
    )


def _scope_identity(project_backend: ProjectBackend) -> str:
    """What ``scope.parquet`` is written from: the analysis region, the grid
    and the containment edges that put cells inside it."""
    feature = project_backend.feature
    return tagged_digest(
        "snapshot_scope",
        SNAPSHOT_SCHEMA_VERSION,
        feature.digest_current_features(feature_type_slug="region"),
        feature.digest_current_features(feature_type_slug="grid_cell"),
        project_backend.feature_relationship.digest_current_relationship_lineage(
            relationship_kind="spatial_containment", child_type_slug="grid_cell"
        ),
    )


def _link_from_another_generation(
    generation_dir: Path, name: str, identity: str
) -> dict[str, Any] | None:
    """Link ``name`` here from a generation whose manifest lists it for
    ``identity``; its manifest entry, or ``None`` when no generation has it."""
    for directory in generation_dir.parent.iterdir():
        if directory == generation_dir:
            continue
        try:
            entry = json.loads((directory / MANIFEST_NAME).read_text())["files"][name]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not isinstance(entry, dict) or entry.get("identity") != identity:
            continue
        started = time.perf_counter()
        try:
            durable_link(directory / name, generation_dir / name)
        except OSError:
            continue  # pruned meanwhile, or another filesystem: write it
        return {**entry, "seconds": round(time.perf_counter() - started, 3)}
    return None


def _sample_point_results_identity(result_sets: Mapping[str, str], cells: str) -> str:
    """What ``sample_point_results.parquet`` is written from: its sets' ids
    (a set's values never change once it succeeded) and ``cells``, the identity
    of the containment edges its ``grid_id`` column is read from."""
    return tagged_digest(
        "snapshot_sample_point_results",
        SNAPSHOT_SCHEMA_VERSION,
        sorted(result_sets.items()),
        cells,
    )


def _point_cells(project_backend: ProjectBackend) -> pa.Table:
    """``feature_id`` and ``grid_id``: each sample point's grid cell, the stored
    containment edge ``grid_sample_point_count`` counts it by."""
    import pyarrow as pa

    parents = project_backend.feature_relationship.current_parent_by_child(
        relationship_kind="spatial_containment",
        child_type_slug="sample_point",
        parent_type_slug="grid_cell",
    )
    return pa.table(
        {
            "feature_id": pa.array([str(c) for c in parents], pa.string()),
            "grid_id": pa.array([str(p) for p in parents.values()], pa.string()),
        }
    )


def _copied_column(generation_dir: Path, slug: str, result_set_id: str) -> Any:
    """``feature_id`` and ``slug``'s column from a generation's per-point file
    that holds it for ``result_set_id`` (this generation first), or None."""
    import pyarrow.parquet as pq

    others = sorted(p for p in generation_dir.parent.iterdir() if p != generation_dir)
    for directory in (generation_dir, *others):
        path = directory / SAMPLE_POINT_RESULTS_NAME
        try:
            metadata = pq.read_schema(path).metadata or {}
        except (OSError, ValueError):
            continue
        if metadata.get(slug.encode()) == result_set_id.encode():
            return pq.read_table(path, columns=["feature_id", slug])
    return None


def _write_sample_point_results(
    project_backend: ProjectBackend,
    generation_dir: Path,
    files: dict[str, Any],
    reuse: Callable[[str, str], bool],
    results: SamplePointResults,
) -> None:
    import pyarrow.parquet as pq

    identity = _sample_point_results_identity(
        results.result_sets,
        project_backend.feature_relationship.digest_current_relationship_lineage(
            relationship_kind="spatial_containment", child_type_slug="sample_point"
        ),
    )
    if reuse(SAMPLE_POINT_RESULTS_NAME, identity):
        return
    table = results.held
    for slug in sorted(set(results.result_sets) - set(table.column_names)):
        column = _copied_column(generation_dir, slug, results.result_sets[slug])
        if column is None:
            (generation_dir / SAMPLE_POINT_RESULTS_NAME).unlink(missing_ok=True)
            files[SAMPLE_POINT_RESULTS_NAME] = {
                "missing_reason": (
                    f"{slug} was reused from an earlier run and no per-point "
                    "file holds its values; the next run that computes it "
                    "writes the file"
                )
            }
            return
        table = table.join(column, "feature_id", join_type="full outer")
    table = table.join(
        _point_cells(project_backend), "feature_id", join_type="left outer"
    )
    table = table.select(["feature_id", "grid_id", *sorted(results.result_sets)])
    table = table.sort_by("feature_id").replace_schema_metadata(
        dict(results.result_sets)
    )
    files[SAMPLE_POINT_RESULTS_NAME] = _write(
        generation_dir,
        SAMPLE_POINT_RESULTS_NAME,
        lambda staged: pq.write_table(
            table,
            staged,
            compression=PARQUET_COMPRESSION,
            compression_level=PARQUET_COMPRESSION_LEVEL,
            row_group_size=PARQUET_ROW_GROUP_SIZE,
        ),
        identity,
    )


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
    sample_points: SamplePointResults | None = None,
) -> list[FileAssetRow]:
    """Write one phase of a generation's snapshot; publish the manifest.

    ``phase="geometry"`` writes the per-layer files, each with
    ``layer_metadata`` beside its ``geo`` key. ``phase="results"`` writes the
    long tables, the reporting scope and, given ``sample_points``, the
    per-point results file. Either skips a file whose identity is
    unchanged (the module docstring), linking it from another generation when
    that is where it is.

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

    def reuse(name: str, identity: str) -> bool:
        """Whether a generation, this one first, holds ``name`` for ``identity``."""
        entry = files.get(name)
        if (
            isinstance(entry, dict)
            and entry.get("identity") == identity
            and (generation_dir / name).is_file()
        ):
            return True
        linked = _link_from_another_generation(generation_dir, name, identity)
        if linked is not None:
            files[name] = linked
        return linked is not None

    if phase == "geometry":
        for spec in layers:
            name = f"{spec.type_slug}.parquet"
            if not project_backend.feature.exists_current_feature_type(spec.type_slug):
                continue
            key = spec.include_grid_layer
            identity = tagged_digest(
                "snapshot_layer",
                SNAPSHOT_SCHEMA_VERSION,
                spec.type_slug,
                project_backend.feature.digest_current_features(
                    feature_type_slug=spec.type_slug
                ),
                dict(layer_metadata or {}),
                # only when set: every other layer keeps its identity
                *([list(spec.include_attributes)] if spec.include_attributes else []),
                *([key, project_backend.grid_layers.digest(key)] if key else []),
            )
            if reuse(name, identity):
                continue
            values = _grid_layer_values(project_backend, key)
            left_out = key is not None and values is None
            files[name] = _write(
                generation_dir,
                name,
                lambda staged, spec=spec, values=values: _export_layer(
                    project_backend,
                    spec,
                    staged,
                    values=values,
                    layer_metadata=layer_metadata,
                ),
                # A file that lacks its column is never taken for the whole one.
                None if left_out else identity,
            )
            if left_out:
                files[name]["missing_layers"] = [key]
    else:

        def write_table(
            name: str,
            export_rows: Callable[..., None],
            layers: Mapping[str, Callable[[], pa.Table]],
            identity: str | None = None,
        ) -> None:
            missing: list[str] = []
            entry = _write(
                generation_dir,
                name,
                lambda staged: missing.extend(
                    _export_rows_and_layers(staged, export_rows, layers)
                ),
                identity,
            )
            if missing:
                entry["missing_layers"] = missing
                # A file that lacks a layer is never taken for the whole one.
                entry.pop("identity", None)
            files[name] = entry

        grid = project_backend.grid_layers
        write_table(
            OBSERVATIONS_NAME,
            project_backend.observation.export_current_observations_parquet,
            {key: partial(grid.table, key) for key in grid.keys()},
        )
        published = published_result_sets(project_backend)
        whole = len(grid.readable(published)) == len(published)
        identity = _results_identity(published)
        if not (whole and reuse(RESULTS_NAME, identity)):
            on_grid = sorted(
                (s for s in published if s.grid_layer_digest is not None),
                key=lambda s: (s.indicator_slug, s.network_mode or ""),
            )
            write_table(
                RESULTS_NAME,
                project_backend.indicator_result.export_current_results_parquet,
                {
                    result_name(s.indicator_slug, s.network_mode): partial(
                        project_backend.grid_layers.result_table, s
                    )
                    for s in on_grid
                },
                identity,
            )
        identity = _scope_identity(project_backend)
        scope = None if reuse(SCOPE_NAME, identity) else _scope_table(project_backend)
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
                identity,
            )
        if sample_points is not None and sample_points.result_sets:
            # Fail open: the per-point file is an extra; losing it must not
            # lose the results and scope files the report and downloads read.
            try:
                _write_sample_point_results(
                    project_backend, generation_dir, files, reuse, sample_points
                )
            except Exception as exc:
                _log.exception("per-point results file not written")
                (generation_dir / SAMPLE_POINT_RESULTS_NAME).unlink(missing_ok=True)
                files[SAMPLE_POINT_RESULTS_NAME] = {
                    "missing_reason": (
                        f"the per-point results could not be written "
                        f"({type(exc).__name__}); run the analysis again"
                    )
                }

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
    "SAMPLE_POINT_RESULTS_NAME",
    "SamplePointResults",
    "SCOPE_GRAINS",
    "SCOPE_NAME",
    "SNAPSHOT_SCHEMA_VERSION",
    "SnapshotLayerSpec",
    "SnapshotPhase",
    "materialize_generation_snapshots",
    "prune_old_generations",
    "published_result_sets",
    "result_name",
    "sample_point_results",
    "snapshots_root",
]
