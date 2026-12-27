"""Generation-snapshot materialization: what a snapshot promises on disk.

Runs against both backends via the shared contract fixtures, because the
promises here are about the artifact, not about one adapter's SQL.
"""

from __future__ import annotations

import json
import operator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pyarrow.parquet as pq
import pytest

from ghsci.analytics.snapshots import open_generation_snapshot
from ghsci.catalog.attribution import credits_metadata, read_credits
from ghsci.loaders.builtins.region import (
    REGION_BUFFERED_SOURCE_RECORD_REF,
    REGION_SOURCE_RECORD_REF,
)
from ghsci.spatial.snapshots import (
    DEFAULT_SNAPSHOT_LAYERS,
    MANIFEST_NAME,
    OBSERVATIONS_NAME,
    RESULTS_NAME,
    SCOPE_NAME,
    SnapshotLayerSpec,
    materialize_generation_snapshots,
    prune_old_generations,
    snapshots_root,
)
from ghsci.storage import grid_layers
from ghsci.storage.ids import ConfigSnapshotId, IndicatorResultGenerationId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import (
    CONTRACT_BACKENDS,
    ingestion_run,
    open_backend,
    open_project,
)
from tests._support.feature_seed import seed_source
from tests._support.grid import grid_source, write_grid, write_layer
from tests._support.indicator_results import seed_grid_result_set

_POLY_WKB_HEX = (
    "0103000000010000000500000000000000000000000000000000000000000000000000F03F"
    "0000000000000000000000000000F03F000000000000F03F00000000000000000000000000"
    "00F03F00000000000000000000000000000000"
)
_LAYERS = (SnapshotLayerSpec("grid_cell", include_grid_layer="population_total"),)
_GENERATION = "11111111-1111-1111-1111-111111111111"


@pytest.fixture(params=CONTRACT_BACKENDS)
def project_backend(request: Any, tmp_path: Path) -> Any:
    with open_backend(request.param, tmp_path / "home") as backend:
        yield open_project(backend).backend


def _seed(backend: Any) -> None:
    squares = write_grid(backend, {f"cell-{i}": (0, i) for i in range(3)})
    people = dict(zip(squares.values(), (0.0, 1.0, 2.0), strict=True))
    write_layer(backend, "population_total", people)


def _build(backend: Any, root: Path, phase: str, **kwargs: Any) -> Any:
    return materialize_generation_snapshots(
        project_backend=backend,
        artifact_root=root,
        data_generation=_GENERATION,
        phase=phase,
        layers=_LAYERS,
        **kwargs,
    )


@pytest.mark.integration
def test_both_phases_publish_files_and_one_manifest_asset(
    project_backend: Any, tmp_path: Path
) -> None:
    _seed(project_backend)
    root = tmp_path / "artifacts"

    _build(project_backend, root, "geometry")
    assets = _build(project_backend, root, "results")

    directory = snapshots_root(root) / _GENERATION
    assert (directory / "grid_cell.parquet").is_file()
    assert (directory / OBSERVATIONS_NAME).is_file()
    assert (directory / RESULTS_NAME).is_file()
    manifest = json.loads((directory / MANIFEST_NAME).read_text())
    assert set(manifest["files"]) == {
        "grid_cell.parquet",
        OBSERVATIONS_NAME,
        RESULTS_NAME,
    }
    assert manifest["data_generation"] == _GENERATION
    # One discovery pointer per generation — the manifest — not one per file:
    # per-file rows would dangle the moment a retention sweep removed them.
    assert len(assets) == 1
    assert assets[0].metadata_json["kind"] == "generation_snapshot_manifest"
    assert assets[0].format == "json"
    # No staged temps survive a successful build.
    assert not list(directory.glob(".*"))


def _seed_regions(backend: Any) -> tuple[Any, list[Any]]:
    """The analysis region, its buffered twin, and containment of the first two
    grid cells in the analysis region (the third lies in the buffer only)."""
    rtype = backend.feature_type.upsert_feature_type(
        type_slug="region", name="Region", geometry_family="polygon"
    )
    source = seed_source(
        backend,
        slot_name="region",
        provider="test",
        integration_role="region",
        loader="region_loader",
        citation={"title": "t", "attribution": "t", "license": "t", "citations": []},
    )
    run = ingestion_run(backend)
    region, _buffered = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=rtype.id,
                type_slug="region",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref=ref,
                valid_from=datetime.now(UTC),
            )
            for ref in (REGION_SOURCE_RECORD_REF, REGION_BUFFERED_SOURCE_RECORD_REF)
        ]
    )
    cells = sorted(
        backend.feature.list_current_features(feature_type_slug="grid_cell"),
        key=lambda f: f.source_record_ref,
    )
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=region.id,
                child_feature_id=cell.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
            for cell in cells[:2]
        ]
    )
    return region, cells


@pytest.mark.integration
def test_each_layer_file_credits_the_generations_data(
    project_backend: Any, tmp_path: Path
) -> None:
    """A layer file passed on carries the OpenStreetMap notice and the population
    dataset its generation's run was certified as, in its file metadata."""
    import pyarrow.parquet as pq

    _seed(project_backend)
    seed_source(
        project_backend,
        slot_name="osm",
        provider="OpenStreetMap",
        integration_role="osm",
        loader="osm_loader",
        citation={"title": "OSM", "attribution": "OSM", "license": "ODbL"},
    )
    population = seed_source(
        project_backend,
        slot_name="population",
        provider="WorldPop",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        citation={"title": "P", "attribution": "P", "license": "CC-BY-4.0"},
    )
    run = project_backend.ingestion_run.start_ingestion_run(
        source_id=population.id,
        orchestrator="test",
        phase_run_id=RunId(UUID(_GENERATION)),
        transformation_step="derive",
        code_version="v1",
        idempotency_key="snapshot-credits",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    project_backend.ingestion_run.complete_ingestion_run(
        run.id,
        status="succeeded",
        completed_at=datetime.now(UTC),
        details_json={
            "population_source": {"dataset_id": "worldpop_r2025a", "certified": True}
        },
    )

    credits = read_credits(project_backend, data_generation=_GENERATION)
    _build(
        project_backend, tmp_path, "geometry", layer_metadata=credits_metadata(credits)
    )

    layer = snapshots_root(tmp_path) / _GENERATION / "grid_cell.parquet"
    credits = json.loads(pq.read_metadata(layer).metadata[b"attribution"])
    assert [c["role"] for c in credits] == ["osm", "population"]
    assert credits[0]["attribution"] == "© OpenStreetMap contributors"
    assert credits[0]["notice"].startswith("Contains information from OpenStreetMap")
    assert credits[1]["doi"] == "10.5258/SOTON/WP00839"


def _seed_areas(backend: Any) -> list[Any]:
    """Two custom areas from one file whose polygons overlap."""
    atype = backend.feature_type.upsert_feature_type(
        type_slug="custom_area", name="Custom area", geometry_family="polygon"
    )
    source = seed_source(
        backend,
        slot_name="custom_areas",
        provider="test",
        integration_role="custom",
        loader="custom_areas",
        citation={"title": "t", "attribution": "t", "license": "t", "citations": []},
    )
    run = ingestion_run(backend)
    return backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=atype.id,
                type_slug="custom_area",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref=f"area-{index}",
                name=f"Area {index}",
                attributes_json={"file_overlaps": True, "other": "not exported"},
                valid_from=datetime.now(UTC),
            )
            for index in range(2)
        ]
    )


@pytest.mark.integration
def test_a_project_with_areas_writes_them_with_whether_they_overlap(
    project_backend: Any, tmp_path: Path
) -> None:
    """The report reads the areas from the snapshot: their polygons, and the file's
    overlap, which decides how the report reads their populations."""
    import pyarrow.parquet as pq

    _seed(project_backend)
    areas = _seed_areas(project_backend)
    root = tmp_path / "artifacts"

    materialize_generation_snapshots(
        project_backend=project_backend,
        artifact_root=root,
        data_generation=_GENERATION,
        phase="geometry",
        layers=DEFAULT_SNAPSHOT_LAYERS,
    )

    path = snapshots_root(root) / _GENERATION / "custom_area.parquet"
    table = pq.read_table(path, columns=["id", "name", "file_overlaps"])
    rows = sorted(zip(*table.to_pydict().values(), strict=True), key=lambda r: r[1])
    assert rows == [
        (str(area.id), f"Area {index}", "true") for index, area in enumerate(areas)
    ]
    manifest = json.loads((path.parent / MANIFEST_NAME).read_text())
    assert "custom_area.parquet" in manifest["files"]


@pytest.mark.integration
def test_the_scope_lists_the_analysis_region_and_its_cells(
    project_backend: Any, tmp_path: Path
) -> None:
    """A buffer-only cell is in the layer but not in the scope."""
    import pyarrow.parquet as pq

    _seed(project_backend)
    region, cells = _seed_regions(project_backend)
    root = tmp_path / "artifacts"
    _build(project_backend, root, "geometry")
    _build(project_backend, root, "results")

    directory = snapshots_root(root) / _GENERATION
    manifest = json.loads((directory / MANIFEST_NAME).read_text())
    assert manifest["snapshot_schema_version"] == 2
    assert SCOPE_NAME in manifest["files"]
    scope = pq.read_table(directory / SCOPE_NAME).to_pylist()
    assert {(r["feature_id"], r["type_slug"]) for r in scope} == {
        (str(region.id), "region"),
        (str(cells[0].id), "grid_cell"),
        (str(cells[1].id), "grid_cell"),
    }


@pytest.mark.integration
def test_no_analysis_region_means_no_scope_file(
    project_backend: Any, tmp_path: Path
) -> None:
    _seed(project_backend)
    root = tmp_path / "artifacts"
    _build(project_backend, root, "results")
    directory = snapshots_root(root) / _GENERATION
    assert not (directory / SCOPE_NAME).exists()
    assert (
        SCOPE_NAME not in json.loads((directory / MANIFEST_NAME).read_text())["files"]
    )


@pytest.mark.integration
def test_every_file_is_zstd_and_each_layer_is_geoparquet_2(
    project_backend: Any, tmp_path: Path
) -> None:
    """Every file a snapshot publishes is zstd, the reporting scope included,
    and each layer file is the one writer's GeoParquet: one `geo` key, the
    native GEOMETRY type in OGC:CRS84, and GDAL opens it."""
    import pyarrow.parquet as pq

    from tests._support.geoparquet import assert_geoparquet, codecs

    _seed(project_backend)
    _seed_regions(project_backend)
    root = tmp_path / "artifacts"
    _build(project_backend, root, "geometry")
    _build(project_backend, root, "results")

    directory = snapshots_root(root) / _GENERATION
    files = json.loads((directory / MANIFEST_NAME).read_text())["files"]
    assert set(files) == {
        "grid_cell.parquet",
        OBSERVATIONS_NAME,
        RESULTS_NAME,
        SCOPE_NAME,
    }
    # No indicator ran here, so the results file has no row group and so no
    # codec to read; the long-table contract test reads it with rows.
    assert pq.ParquetFile(directory / RESULTS_NAME).metadata.num_rows == 0
    for name in ("grid_cell.parquet", OBSERVATIONS_NAME, SCOPE_NAME):
        assert codecs(directory / name) == {"ZSTD"}, name
    assert_geoparquet(directory / "grid_cell.parquet", rows=3)


@pytest.mark.integration
def test_an_unchanged_file_is_kept_and_a_changed_one_rewritten(
    project_backend: Any, tmp_path: Path
) -> None:
    """Re-running a pass whose inputs did not move (the report phase after the
    indicator run's own pass) writes nothing; new results, or a new grid, are
    written, never left as the previous run's."""
    _seed(project_backend)
    root = tmp_path / "artifacts"
    _build(project_backend, root, "geometry")
    _build(project_backend, root, "results")
    directory = snapshots_root(root) / _GENERATION
    kept = ("grid_cell.parquet", RESULTS_NAME)

    def written() -> dict[str, int]:
        return {name: (directory / name).stat().st_mtime_ns for name in kept}

    def manifest() -> dict[str, Any]:
        files = json.loads((directory / MANIFEST_NAME).read_text())["files"]
        return {name: files[name] for name in kept}

    before, files = written(), manifest()
    _build(project_backend, root, "geometry")
    _build(project_backend, root, "results")
    assert written() == before
    assert manifest() == files

    import pyarrow.parquet as pq

    result_set, _ = seed_grid_result_set(project_backend, [1.0, 2.0], [5.0, 6.0])
    # mode-less, like the sets of an indicator that reads no network
    project_backend.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(uuid4()),
        scenario_id=None,
        network_mode=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        result_set_ids=[result_set],
        published_at=datetime.now(UTC),
    )
    _build(project_backend, root, "geometry")
    _build(project_backend, root, "results")
    after = manifest()
    for name in kept:
        assert after[name]["identity"] != files[name]["identity"], name
        assert after[name]["sha256"] != files[name]["sha256"], name
    assert pq.ParquetFile(directory / RESULTS_NAME).metadata.num_rows == 2


@pytest.mark.integration
def test_a_new_generation_links_the_files_whose_inputs_are_unchanged(
    project_backend: Any, tmp_path: Path
) -> None:
    """Every data preparation opens a new generation directory. What it left
    alone is the same file, so the new generation links it (one inode, no
    export) and its manifest records the same identity."""
    _seed(project_backend)
    root = tmp_path / "artifacts"
    for generation in (_GENERATION, "22222222-2222-2222-2222-222222222222"):
        for phase in ("geometry", "results"):
            materialize_generation_snapshots(
                project_backend=project_backend,
                artifact_root=root,
                data_generation=generation,
                phase=phase,
                layers=_LAYERS,
            )
    first, second = (
        snapshots_root(root) / generation
        for generation in (_GENERATION, "22222222-2222-2222-2222-222222222222")
    )
    manifests = [
        json.loads((d / MANIFEST_NAME).read_text())["files"] for d in (first, second)
    ]
    for name in ("grid_cell.parquet", RESULTS_NAME):
        assert (second / name).stat().st_ino == (first / name).stat().st_ino, name
        assert manifests[1][name]["identity"] == manifests[0][name]["identity"]
        assert manifests[1][name]["sha256"] == manifests[0][name]["sha256"]


@pytest.mark.integration
def test_a_failed_pass_leaves_no_manifest(
    project_backend: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Absence of a manifest is the signal a reader relies on. A partial
    directory must never be readable as a complete snapshot."""
    _seed(project_backend)
    root = tmp_path / "artifacts"

    def boom(**_: Any) -> None:
        raise RuntimeError("export failed")

    monkeypatch.setattr(
        project_backend.observation, "export_current_observations_parquet", boom
    )
    with pytest.raises(RuntimeError, match="export failed"):
        _build(project_backend, root, "results")

    directory = snapshots_root(root) / _GENERATION
    assert not (directory / MANIFEST_NAME).exists()
    # The staged temp is cleaned up rather than left to look like an artifact.
    assert not list(directory.glob(".*"))


def _observe(backend: Any, key: str, values: dict[Any, float | None]) -> None:
    """``values`` as observation rows, with the unit ``write_layer`` gives."""
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=feature_id,
                source_id=grid_source(backend).id,
                ingestion_run_id=ingestion_run(backend),
                attribute_key=key,
                value_type="numeric",
                value_numeric=value,
                quality_flag="null" if value is None else "ok",
                unit="u",
                valid_from=datetime.now(UTC),
            )
            for feature_id, value in values.items()
        ]
    )


def _observations(root: Path) -> pq.ParquetFile:
    return pq.ParquetFile(snapshots_root(root) / _GENERATION / OBSERVATIONS_NAME)


@pytest.mark.integration
def test_the_export_holds_the_rows_then_each_layer(
    project_backend: Any, tmp_path: Path
) -> None:
    squares = write_grid(project_backend, {"a": (0, 0), "b": (0, 1), "c": (1, 0)})
    a, b, _ = squares.values()
    region, _ = _seed_regions(project_backend)
    _observe(project_backend, "green_share", {region.id: 0.4})
    write_layer(project_backend, "ndvi_mean", {b: None, a: 1.5})
    write_layer(project_backend, "green_share", {a: 0.1 + 0.2})
    _build(project_backend, tmp_path, "results")

    exported = _observations(tmp_path)

    def row(feature_id: Any, key: str, value: float | None) -> dict[str, Any]:
        return {
            "feature_id": str(feature_id),
            "attribute_key": key,
            "value_type": "numeric",
            "value_numeric": value,
            "value_text": None,
            "value_json": None,
            "unit": "u",
            "quality_flag": "null" if value is None else "ok",
        }

    by_id = operator.itemgetter("feature_id")
    # the rows, then a row group per layer
    groups = [
        sorted(exported.read_row_group(i).to_pylist(), key=by_id)
        for i in range(exported.num_row_groups)
    ]
    assert groups == [
        [row(region.id, "green_share", 0.4)],
        [row(a, "green_share", 0.1 + 0.2)],
        sorted([row(a, "ndvi_mean", 1.5), row(b, "ndvi_mean", None)], key=by_id),
    ]


@pytest.mark.integration
def test_a_grid_without_layers_exports_its_rows_alone(
    project_backend: Any, tmp_path: Path
) -> None:
    write_grid(project_backend, {"a": (0, 0)})
    region, _ = _seed_regions(project_backend)
    _observe(project_backend, "green_share", {region.id: 0.4})
    _build(project_backend, tmp_path, "results")

    rows = tmp_path / "rows.parquet"
    project_backend.observation.export_current_observations_parquet(output_path=rows)
    exported = snapshots_root(tmp_path) / _GENERATION / OBSERVATIONS_NAME
    assert exported.read_bytes() == rows.read_bytes()


def _exported(root: Path) -> tuple[set[str], dict[str, Any]]:
    """The keys ``observations.parquet`` holds, and its manifest entry."""
    directory = snapshots_root(root) / _GENERATION
    keys = _observations(root).read(["attribute_key"]).column(0).to_pylist()
    manifest = json.loads((directory / MANIFEST_NAME).read_text())
    return set(keys), manifest["files"][OBSERVATIONS_NAME]


@pytest.mark.integration
@pytest.mark.parametrize("lost", ["file", "content", "squares"])
def test_a_layer_that_cannot_be_read_is_left_out_and_named(
    project_backend: Any,
    tmp_path: Path,
    lost: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    a, *_ = write_grid(project_backend, {"a": (0, 0)}).values()
    region, _ = _seed_regions(project_backend)
    _observe(project_backend, "green_share", {region.id: 0.4})
    write_layer(project_backend, "lst_c", {a: 1.0})
    write_layer(project_backend, "ndvi_mean", {a: 2.0})
    if lost != "squares":
        digest = project_backend.grid_layers.digest("lst_c")
        (path,) = (tmp_path / "home").rglob(f"{digest}.tif")
        if lost == "file":
            path.unlink()
        else:
            path.write_bytes(b"damaged")
        missing = ["lst_c"]
    else:
        project_backend.feature.retire_current_features_of_type("grid_cell")
        grid_layers._INDEXES.clear()  # as a new process reads it
        missing = ["lst_c", "ndvi_mean"]

    _build(project_backend, tmp_path, "results")

    keys, entry = _exported(tmp_path)
    assert keys == {"green_share", "lst_c", "ndvi_mean"} - set(missing)
    assert entry["missing_layers"] == missing
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert all(any(key in message for message in warned) for key in missing)
    # its reader opens it
    with open_generation_snapshot(tmp_path, _GENERATION).session() as con:
        read = con.execute("SELECT DISTINCT attribute_key FROM observations")
        assert {key for (key,) in read.fetchall()} == keys


@pytest.mark.integration
def test_a_layer_that_is_back_is_exported_again(
    project_backend: Any, tmp_path: Path
) -> None:
    """In the same generation and in a later one: the incomplete file is not reused."""
    a, *_ = write_grid(project_backend, {"a": (0, 0)}).values()
    write_layer(project_backend, "lst_c", {a: 1.0})
    (path,) = (tmp_path / "home").rglob("*.tif")
    content = path.read_bytes()
    path.unlink()
    _build(project_backend, tmp_path, "results")
    assert _exported(tmp_path)[1]["missing_layers"] == ["lst_c"]

    path.write_bytes(content)
    later = "22222222-2222-2222-2222-222222222222"
    materialize_generation_snapshots(
        project_backend=project_backend,
        artifact_root=tmp_path,
        data_generation=later,
        phase="results",
    )
    _build(project_backend, tmp_path, "results")

    keys, entry = _exported(tmp_path)
    assert keys == {"lst_c"} and "missing_layers" not in entry
    other = snapshots_root(tmp_path) / later
    assert pq.read_metadata(other / OBSERVATIONS_NAME).num_rows == 1
    files = json.loads((other / MANIFEST_NAME).read_text())["files"]
    assert "missing_layers" not in files[OBSERVATIONS_NAME]


@pytest.mark.integration
def test_any_other_read_error_of_a_layer_fails_the_pass(
    project_backend: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A database that fails is an error, not a layer that cannot be read."""
    a, *_ = write_grid(project_backend, {"a": (0, 0)}).values()
    write_layer(project_backend, "lst_c", {a: 1.0})

    def fail(key: str) -> Any:
        raise RuntimeError("no database")

    monkeypatch.setattr(project_backend.grid_layers, "table", fail)
    with pytest.raises(RuntimeError, match="no database"):
        _build(project_backend, tmp_path, "results")

    assert not list((snapshots_root(tmp_path) / _GENERATION).iterdir())


@pytest.mark.integration
def test_pruning_keeps_the_newest_and_never_the_current(tmp_path: Path) -> None:
    """Ordered by the manifest's timestamp, not the directory name: generation
    ids are UUIDs and do not sort by time. A directory with no readable
    manifest is a crashed build and is pruned first."""
    root = tmp_path / "artifacts"
    base = snapshots_root(root)
    for name, created in (
        ("gen-old", "2026-01-01T00:00:00Z"),
        ("gen-mid", "2026-02-01T00:00:00Z"),
        ("gen-new", "2026-03-01T00:00:00Z"),
        ("gen-current", "2026-04-01T00:00:00Z"),
    ):
        directory = base / name
        directory.mkdir(parents=True)
        (directory / MANIFEST_NAME).write_text(json.dumps({"created_at": created}))
    crashed = base / "gen-partial"
    crashed.mkdir()
    (crashed / "grid_cell.parquet").write_bytes(b"")

    removed = prune_old_generations(root, keep=2, protect=frozenset({"gen-current"}))

    assert set(removed) == {"gen-partial", "gen-old"}
    assert {d.name for d in base.iterdir()} == {"gen-mid", "gen-new", "gen-current"}


@pytest.mark.integration
def test_pruning_is_disabled_by_keep_zero(tmp_path: Path) -> None:
    """A deployment doing longitudinal work keeps its history."""
    root = tmp_path / "artifacts"
    directory = snapshots_root(root) / "gen-old"
    directory.mkdir(parents=True)
    (directory / MANIFEST_NAME).write_text(json.dumps({"created_at": "2020-01-01"}))

    assert prune_old_generations(root, keep=0, protect=frozenset()) == []
    assert directory.is_dir()


@pytest.mark.integration
def test_grid_results_keep_flags_and_distinguish_absence_from_null(
    project_backend: Any, tmp_path: Path
) -> None:
    from tests._support.indicator_results import (
        complete_on_grid,
        open_set,
        publish,
        seed_definition,
    )

    seed_definition(project_backend)
    a, b, _ = write_grid(
        project_backend, {"a": (0, 0), "b": (0, 1), "c": (0, 2)}
    ).values()
    result = open_set(project_backend)
    complete_on_grid(project_backend, result.id, {a: 1.0, b: None}, {a: "low_coverage"})
    publish(project_backend, result)
    _build(project_backend, tmp_path, "results")
    rows = pq.read_table(
        snapshots_root(tmp_path) / _GENERATION / RESULTS_NAME
    ).to_pylist()
    assert {r["feature_id"]: (r["value_numeric"], r["quality_flag"]) for r in rows} == {
        str(a): (1.0, "low_coverage"),
        str(b): (None, "null"),
    }


@pytest.mark.integration
def test_result_export_without_flags_is_rebuilt_for_the_same_sets(
    project_backend: Any, tmp_path: Path
) -> None:
    from ghsci._hashing import tagged_digest
    from tests._support.indicator_results import publish

    result_id, _ = seed_grid_result_set(project_backend, [2.0, None])
    publish(project_backend, project_backend.indicator_result.get_result_set(result_id))
    _build(project_backend, tmp_path, "results")
    directory = snapshots_root(tmp_path) / _GENERATION
    path = directory / RESULTS_NAME
    manifest = directory / MANIFEST_NAME
    record = json.loads(manifest.read_text())
    # Simulate the prior writer with exactly the same published set.
    pq.write_table(pq.read_table(path).drop(["quality_flag"]), path)
    record["files"][RESULTS_NAME]["identity"] = tagged_digest(
        "snapshot_results", 2, [str(result_id)]
    )
    manifest.write_text(json.dumps(record))

    _build(project_backend, tmp_path, "results")
    assert sorted(pq.read_table(path)["quality_flag"].to_pylist()) == ["null", "ok"]
