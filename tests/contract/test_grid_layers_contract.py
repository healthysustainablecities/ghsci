"""The store of grid layers (ADR 0028): one file per key, one row that names it."""

from __future__ import annotations

import json
import math
import os
import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio

from ghsci.storage import grid_layers
from ghsci.storage.errors import GridLayerUnavailable
from ghsci.storage.ids import FeatureId, ProjectId
from ghsci.storage.project_lifecycle import ProjectLifecycle
from tests._support.backends import (
    POSTGRES_DSN_ENV,
    _unique_schema,
    open_backend,
    open_project,
)
from tests._support.grid import (
    LATTICE,
    grid_batch,
    layer_write,
    write_grid,
    write_layer,
)

pytestmark = pytest.mark.contract

# Negative rows and a gap: the raster starts at the smallest of each. The rows are
# past the raster's height, as -3 to -1 would index a raster 3 high unshifted.
CELLS = {"a": (-9, 7), "b": (-9, 8), "c": (-7, 7), "d": (-7, 9)}


@pytest.fixture
def home(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield b


@pytest.fixture
def backend(home: Any) -> Any:
    return open_project(home).backend


@pytest.fixture
def directory(home: Any, backend: Any) -> Path:
    path: Path = home.project_lifecycle.grid_dir(backend.project_id)
    return path


def test_a_layer_reads_back_with_and_without_nulls(backend: Any) -> None:
    a, b, c, _ = write_grid(backend, CELLS).values()
    write_layer(backend, "lst_c", {a: 31.5, b: None, c: 0.1 + 0.2})

    layers = backend.grid_layers
    assert layers.values("lst_c") == {a: 31.5, c: 0.1 + 0.2}
    assert layers.values("lst_c", include_nulls=True) == {
        a: 31.5,
        b: None,
        c: 0.1 + 0.2,
    }
    assert layers.keys() == ["lst_c"]


def test_the_file_holds_the_state_of_each_square(backend: Any, directory: Path) -> None:
    """The codes are the format: 0 no record, 1 ok, 2 null."""
    a, b, c, _ = write_grid(backend, CELLS).values()
    write_layer(backend, "lst_c", {a: 31.5, b: None, c: 2.5})

    (path,) = directory.iterdir()
    with rasterio.open(path) as src:
        assert src.read(2).tolist() == [[1, 2, 0], [0, 0, 0], [1, 0, 0]]


def test_values_land_by_id_whatever_the_order(backend: Any) -> None:
    ids = list(write_grid(backend, CELLS).values())
    values = {fid: float(i) for i, fid in enumerate(ids)}
    layers = backend.grid_layers
    write_layer(backend, "k", values)
    before = layers.values("k"), layers.digest("k")
    assert before[0] == values

    write_layer(backend, "k", dict(reversed(values.items())))

    assert (layers.values("k"), layers.digest("k")) == before


def test_another_handle_reads_the_same_squares(backend: Any, home: Any) -> None:
    """The index is built from what is stored, not from what the writer held."""
    a, b, c, d = write_grid(backend, CELLS).values()
    values = {d: 4.0, b: 2.0, a: 1.0, c: 3.0}
    write_layer(backend, "k", values)
    home.close_project_backend(backend.project_id)
    grid_layers._INDEXES.clear()  # as a new process reads it

    other = home.open_project_backend(backend.project_id)

    assert other is not backend
    assert other.grid_layers.grid().lattice == LATTICE
    assert other.grid_layers.values("k") == values


def test_a_new_handle_does_not_read_the_squares_again(
    backend: Any, home: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A handle lasts one request on the shared database, and reading the squares
    of a large grid takes seconds."""
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    home.close_project_backend(backend.project_id)
    other = home.open_project_backend(backend.project_id)
    reads: list[Any] = []
    listed = other.feature.list_current_feature_attribute
    monkeypatch.setattr(
        other.feature,
        "list_current_feature_attribute",
        lambda **kw: (reads.append(kw), listed(**kw))[1],
    )

    assert other.grid_layers.values("k") == {a: 1.0}
    assert reads == []

    # another grid is read, once
    z, *_ = write_grid(other, {"z": (0, 0), "y": (0, 1)}).values()
    write_layer(other, "k", {z: 2.0})
    reads.clear()
    assert other.grid_layers.values("k") == {z: 2.0}
    assert reads == []


def test_an_identical_write_changes_nothing(backend: Any, directory: Path) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    layers = backend.grid_layers
    write_layer(backend, "k", {a: 1.0})
    first_run = layers.input("k").ingestion_run_id

    write_layer(backend, "k", {a: 1.0})

    assert layers.input("k").ingestion_run_id == first_run
    assert len(list(directory.glob("*.tif"))) == 1


def test_the_same_lineage_in_other_types_changes_nothing(backend: Any) -> None:
    """A stored lineage comes back as JSON: a tuple as a list."""
    a, *_ = write_grid(backend, CELLS).values()
    lineage = {"years": (2020, 2021), "method": "contract"}
    first, second = (
        replace(layer_write(backend, "k", {a: 1.0}), lineage_json=lineage)
        for _ in range(2)
    )
    backend.grid_layers.put(first)
    backend.grid_layers.put(second)

    row = backend.grid_layers.input("k")
    assert first.ingestion_run_id != second.ingestion_run_id
    assert row.ingestion_run_id == first.ingestion_run_id


def test_other_facts_replace_the_row_and_keep_the_file(
    backend: Any, directory: Path
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    layers = backend.grid_layers
    write_layer(backend, "k", {a: 1.0})
    digest = layers.digest("k")

    for change in ({"unit": "degC"}, {"lineage_json": {"method": "other"}}):
        write = replace(layer_write(backend, "k", {a: 1.0}), **change)
        layers.put(write)
        row = layers.input("k")
        assert row.ingestion_run_id == write.ingestion_run_id
        assert (row.unit, row.lineage_json) == (write.unit, write.lineage_json)
        assert row.digest == digest
    assert [p.stem for p in directory.iterdir()] == [digest]


def test_a_changed_grid_drops_its_layers(backend: Any) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "lst_c", {a: 1.0})

    write_grid(backend, {**CELLS, "e": (5, 5)})

    layers = backend.grid_layers
    assert layers.input("lst_c") is None and layers.digest("lst_c") is None
    with pytest.raises(GridLayerUnavailable):
        layers.values("lst_c")


def test_the_same_grid_again_keeps_its_layers(backend: Any) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "lst_c", {a: 1.0})
    digest = backend.grid_layers.digest("lst_c")

    write_grid(backend, dict(reversed(CELLS.items())))

    assert digest is not None
    assert backend.grid_layers.digest("lst_c") == digest
    assert backend.grid_layers.values("lst_c") == {a: 1.0}


def test_the_order_the_squares_are_listed_in_is_not_the_grid(
    backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = write_grid(backend, CELLS).values()
    values = {fid: float(i) for i, fid in enumerate(ids)}
    write_layer(backend, "k", values)
    listed = backend.feature.list_current_feature_attribute
    monkeypatch.setattr(
        backend.feature,
        "list_current_feature_attribute",
        lambda **kw: dict(reversed(listed(**kw).items())),
    )
    grid_layers._INDEXES.clear()  # as a new process reads it

    assert backend.grid_layers.values("k") == values


@pytest.mark.parametrize("columnar", [True, False])
def test_either_batch_form_records_the_grid(backend: Any, columnar: bool) -> None:
    def apply(lattice: Any) -> None:
        batch = grid_batch(backend, CELLS, lattice)
        backend.apply_curated_write_batch(batch if columnar else batch.materialize())

    apply(LATTICE)
    layers = backend.grid_layers
    assert layers.grid().lattice == LATTICE
    a = backend.feature.list_current_feature_ids(feature_type_slug="grid_cell")[0]
    write_layer(backend, "k", {a: 1.0})

    # The same squares on another lattice are another grid.
    moved = LATTICE._replace(crs="EPSG:3857")
    apply(moved)
    assert layers.grid().lattice == moved and layers.input("k") is None

    write_layer(backend, "k", {a: 1.0})
    apply(None)
    assert layers.grid() is None and layers.input("k") is None
    with pytest.raises(GridLayerUnavailable):
        layers.values("k")


def test_a_failed_apply_records_no_grid(backend: Any) -> None:
    with pytest.raises(RuntimeError), backend.unit_of_work():
        write_grid(backend, CELLS)
        raise RuntimeError("stop")
    assert backend.grid_layers.grid() is None


def test_two_squares_at_one_place_are_refused(backend: Any) -> None:
    with pytest.raises(ValueError, match="row and column"):
        write_grid(backend, {"a": (0, 0), "b": (0, 0)})
    assert backend.grid_layers.grid() is None
    # The squares went with the refusal: one transaction holds both.
    assert not backend.feature.list_current_feature_ids(feature_type_slug="grid_cell")


def test_squares_changed_behind_the_grid_hide_its_layers(backend: Any) -> None:
    """A layer is shown only on the squares it was written for."""
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    backend.feature.retire_current_features_of_type("grid_cell")
    grid_layers._INDEXES.clear()  # as a new process reads it

    with pytest.raises(GridLayerUnavailable):
        backend.grid_layers.values("k")
    with pytest.raises(ValueError, match="squares changed"):
        write_layer(backend, "k", {a: 1.0})


@pytest.mark.parametrize("written", [True, False])
def test_a_grid_replaced_between_row_and_col_is_looked_up_again(
    backend: Any, monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    """``row`` and ``col`` are two queries: a new grid can land between them."""
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    grid_layers._INDEXES.clear()  # as a new process reads it
    listed = backend.feature.list_current_feature_attribute
    new: dict[FeatureId, float | None] = {}

    def swapped(**kw: Any) -> Any:
        found = listed(**kw)
        monkeypatch.setattr(backend.feature, "list_current_feature_attribute", listed)
        z, *_ = write_grid(backend, {"z": (0, 0), "y": (0, 1)}).values()
        if written:
            new[z] = 2.0
            write_layer(backend, "k", new)
            grid_layers._INDEXES.clear()
        return found

    monkeypatch.setattr(backend.feature, "list_current_feature_attribute", swapped)

    if written:
        assert backend.grid_layers.values("k") == new
    else:
        with pytest.raises(GridLayerUnavailable):
            backend.grid_layers.values("k")
    assert backend.feature.list_current_feature_attribute == listed


def test_a_missing_file_is_not_a_layer(backend: Any, directory: Path) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "lst_c", {a: 1.0})
    (path,) = directory.iterdir()
    path.unlink()

    layers = backend.grid_layers
    # It stays a key of the project, so a reader of every layer can name it.
    assert layers.digest("lst_c") is None and layers.keys() == ["lst_c"]
    with pytest.raises(GridLayerUnavailable):
        layers.values("lst_c")

    # The same values again bring the file back.
    write_layer(backend, "lst_c", {a: 1.0})
    assert layers.values("lst_c") == {a: 1.0}


def test_a_file_gone_between_row_and_read_is_looked_up_again(
    backend: Any, directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ghsci.storage import grid_layers

    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    read = grid_layers.read_grid_file

    def replaced(path: Path, *digests: str) -> Any:
        monkeypatch.setattr(grid_layers, "read_grid_file", read)
        path.unlink()
        write_layer(backend, "k", {a: 2.0})
        return read(path, *digests)

    monkeypatch.setattr(grid_layers, "read_grid_file", replaced)
    assert backend.grid_layers.values("k") == {a: 2.0}

    def removed(path: Path, *digests: str) -> Any:
        path.unlink(missing_ok=True)
        return read(path, *digests)

    monkeypatch.setattr(grid_layers, "read_grid_file", removed)
    with pytest.raises(GridLayerUnavailable):
        backend.grid_layers.values("k")


def _cut(path: Path) -> None:
    os.truncate(path, path.stat().st_size // 2)


def _other_values(path: Path) -> None:
    """A sound file that is not this layer: what a file GDAL reads as empty is."""
    with rasterio.open(path, "r+") as dst:
        dst.write(np.zeros(dst.shape), 2)


@pytest.mark.parametrize("damage", [_cut, _other_values])
def test_a_damaged_file_is_not_a_layer(
    backend: Any, directory: Path, damage: Any
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "lst_c", {a: 1.0})
    (path,) = directory.iterdir()
    damage(path)

    with pytest.raises(GridLayerUnavailable, match=path.name) as caught:
        backend.grid_layers.values("lst_c")
    assert isinstance(caught.value.__cause__, OSError)

    # As the message says: without the file, the same values bring it back.
    path.unlink()
    write_layer(backend, "lst_c", {a: 1.0})
    assert backend.grid_layers.values("lst_c") == {a: 1.0}


@pytest.mark.parametrize("bad", ["unknown id", "repeated id", "length", "infinity"])
def test_a_bad_layer_is_refused_and_leaves_nothing(
    backend: Any, directory: Path, bad: str
) -> None:
    a, b, *_ = write_grid(backend, CELLS).values()
    ids, values = {
        "unknown id": ([a, FeatureId(uuid4())], [1.0, 2.0]),
        "repeated id": ([a, a], [1.0, 2.0]),
        "length": ([a, b], [1.0]),
        "infinity": ([a, b], [1.0, math.inf]),
    }[bad]
    write = replace(
        layer_write(backend, "k", {}), feature_ids=ids, values=np.array(values)
    )

    with pytest.raises(ValueError):
        backend.grid_layers.put(write)

    assert backend.grid_layers.input("k") is None
    assert not directory.exists() or list(directory.iterdir()) == []


def test_a_layer_needs_a_grid(backend: Any) -> None:
    with pytest.raises(ValueError, match="no grid"):
        write_layer(backend, "k", {})


def test_a_rollback_keeps_the_previous_layer(backend: Any) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    old = {a: 1.0}
    write_layer(backend, "k", old)
    layers = backend.grid_layers

    with pytest.raises(RuntimeError), backend.unit_of_work():
        write_layer(backend, "k", {a: 2.0})
        assert layers.values("k") == {a: 2.0}
        raise RuntimeError("stop")

    assert layers.values("k") == old


def test_retire_removes_the_named_keys_alone(backend: Any) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    for key in ("x", "y", "z"):
        write_layer(backend, key, {a: 1.0})
    layers = backend.grid_layers

    layers.retire([])
    assert layers.keys() == ["x", "y", "z"]
    with backend.unit_of_work():
        layers.retire(["x", "y", "never stored"])
        write_layer(backend, "y", {a: 2.0})

    assert layers.keys() == ["y", "z"] and layers.input("x") is None
    assert layers.values("y") == {a: 2.0}


def _leftovers(directory: Path) -> None:
    """A file no row names, and the temporary file of a write that died."""
    orphan = directory / f"{'0' * 64}.tif"
    temporary = directory / f".{'1' * 32}-{'2' * 64}.tif.tmp"
    for path in (orphan, temporary):
        path.write_bytes(b"x")


def test_prune_keeps_the_files_in_use(backend: Any, directory: Path) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    layers = backend.grid_layers
    assert layers.prune(()) == 0  # before any layer there is no folder
    write_layer(backend, "ndvi_mean", {a: 1.0})
    write_layer(backend, "lst_c", {a: 1.5})
    write_layer(backend, "lst_c", {a: 2.0})
    _leftovers(directory)

    assert layers.prune(()) == 3

    assert {p.stem for p in directory.iterdir()} == {
        layers.digest("ndvi_mean"),
        layers.digest("lst_c"),
    }
    assert layers.values("lst_c") == {a: 2.0}
    assert layers.prune(()) == 0


def test_prune_removes_nothing_when_the_rows_cannot_be_read(
    backend: Any, directory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    _leftovers(directory)
    before = set(directory.iterdir())

    def unreadable() -> Any:
        raise RuntimeError("no database")

    monkeypatch.setattr(backend.grid_layers._records, "inputs", unreadable)
    with pytest.raises(RuntimeError, match="no database"):
        backend.grid_layers.prune(())

    assert set(directory.iterdir()) == before


def test_prune_removes_nothing_without_a_grid_record(
    backend: Any, directory: Path
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    backend.grid_layers.record_grid(None)
    before = set(directory.iterdir())

    assert backend.grid_layers.prune(()) == 0

    assert before and set(directory.iterdir()) == before


def test_two_projects_do_not_see_each_other(home: Any, backend: Any) -> None:
    other = open_project(home).backend
    a, *_ = write_grid(backend, CELLS).values()
    z, *_ = write_grid(other, {"z": (0, 0)}).values()
    write_layer(backend, "k", {a: 1.0})
    write_layer(other, "k", {z: 2.0})

    assert backend.grid_layers.values("k") == {a: 1.0}
    assert other.grid_layers.values("k") == {z: 2.0}
    other.grid_layers.retire(["k"])
    other.grid_layers.record_grid(None)
    assert backend.grid_layers.values("k") == {a: 1.0}


# ---- the migration ---------------------------------------------------------

_KEPT = {("green_share", "region")}


def test_the_migration_clears_grid_rows_results_and_manifests(
    backend_kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if backend_kind == "duckdb":
        upgraded = _upgraded_duckdb(tmp_path)
    else:
        upgraded = _upgraded_postgres(tmp_path, monkeypatch)
    (kept, notes, manifests, attributes), results = upgraded

    assert kept == _KEPT
    assert notes == len(_KEPT)
    assert manifests == 0
    # The square's copy of its people goes; the rest of a place's attributes stays.
    assert attributes == {
        "grid_cell": {"row": 0, "col": None, "share": 0.1},
        "region": {"population_total": 7.0},
    }
    # Every result goes, with its rows, its generation and its publication: nearly
    # all of them are made from the grid's.
    assert results == dict.fromkeys(_RESULT_TABLES, 0)


_RESULT_TABLES = (
    "indicator_result",
    "indicator_result_set",
    "indicator_result_generation",
    "indicator_result_generation_member",
    "indicator_result_publication",
)
_ATTRIBUTES: dict[str, dict[str, Any]] = {
    "grid_cell": {"row": 0, "col": None, "share": 0.1, "population_total": 9.0},
    "region": {"population_total": 7.0},
}


def _seed(execute: Any, curated: str, catalog: str, project: str | None) -> None:
    """``lst_c`` and the population on a square (and a retired ``lst_c``),
    ``green_share`` on the region, one manifest; a lineage note each."""

    def insert(table: str, **row: Any) -> None:
        if project is not None:
            row["project_id"] = project
        execute(
            f"INSERT INTO {table} ({', '.join(row)}) "  # noqa: S608 - test names
            f"VALUES ({', '.join(['%s'] * len(row))})",
            list(row.values()),
        )

    ids = {
        name: str(uuid4())
        for name in ("source", "run", "grid_cell", "region", "grid_type", "region_type")
    }
    now = "2026-01-01T00:00:00"
    insert(
        f"{catalog}.data_source",
        id=ids["source"],
        slot_name="s",
        provider="p",
        storage_type="raster",
        integration_role="custom",
        loader="l",
        title="t",
        attribution="a",
        license="l",
    )
    insert(
        f"{catalog}.ingestion_run",
        id=ids["run"],
        source_id=ids["source"],
        orchestrator="o",
        phase_run_id=str(uuid4()),
        transformation_step="standardize",
        code_version="v",
        idempotency_key="k",
        status="succeeded",
        started_at=now,
        config_snapshot_id=str(uuid4()),
    )
    insert(
        f"{catalog}.loader_output_manifest",
        ingestion_run_id=ids["run"],
        integration_role="urban_heat",
    )
    for slug in ("grid_cell", "region"):
        type_id = str(uuid4())
        insert(
            f"{curated}.feature_type",
            id=type_id,
            type_slug=slug,
            name=slug,
            geometry_family="polygon",
        )
        point = "ST_GeomFromText('POINT(0 0)')"
        if project is not None:
            point = "ST_GeomFromText('POINT(0 0)', 4326)"
        tenant = ("", "") if project is None else (", project_id", f", '{project}'")
        execute(
            f"INSERT INTO {curated}.feature (id, feature_type_id, type_slug, "  # noqa: S608
            "source_id, ingestion_run_id, source_record_ref, valid_from, "
            f"attributes_json, is_current, geometry{tenant[0]}) "
            f"VALUES (%s, %s, %s, %s, %s, 'r', %s, %s, TRUE, {point}{tenant[1]})",
            [
                ids[slug],
                type_id,
                slug,
                ids["source"],
                ids["run"],
                now,
                json.dumps(_ATTRIBUTES[slug]),
            ],
        )
    for key, slug, current in (
        ("lst_c", "grid_cell", True),
        ("lst_c", "grid_cell", False),
        ("population_total", "grid_cell", True),
        ("green_share", "region", True),
    ):
        observation = str(uuid4())
        insert(
            f"{curated}.observation",
            id=observation,
            feature_id=ids[slug],
            source_id=ids["source"],
            ingestion_run_id=ids["run"],
            attribute_key=key,
            value_type="numeric",
            value_numeric=1.0,
            valid_from=now,
            valid_to=None if current else now,
            is_current=current,
        )
        insert(
            f"{curated}.observation_lineage",
            observation_id=observation,
            lineage_json=json.dumps({"n": 1}),
        )
    generation = str(uuid4())
    insert(
        f"{curated}.indicator_result_generation",
        id=generation,
        config_snapshot_id=str(uuid4()),
        published_at=now,
    )
    for slug in ("grid_cell", "region"):
        result_set = str(uuid4())
        # The one table here that all projects share.
        execute(
            f"INSERT INTO {curated}.indicator_definition (slug, name, version, "  # noqa: S608
            "status, computation_kind, implementation_ref, result_grain, value_type) "
            "VALUES (%s, 'n', 'v1', 'active', 'direct', 't', %s, 'numeric')",
            [f"on_{slug}", slug],
        )
        insert(
            f"{curated}.indicator_result_set",
            id=result_set,
            indicator_slug=f"on_{slug}",
            task_run_id=str(uuid4()),
            config_snapshot_id=str(uuid4()),
            parameters_hash="h",
            input_fingerprint="f",
            code_version="v",
            status="succeeded",
        )
        insert(
            f"{curated}.indicator_result",
            id=str(uuid4()),
            result_set_id=result_set,
            feature_id=ids[slug],
            value_type="numeric",
            value_numeric=1.0,
        )
        insert(
            f"{curated}.indicator_result_generation_member",
            generation_id=generation,
            indicator_slug=f"on_{slug}",
            result_set_id=result_set,
        )
    insert(
        f"{curated}.indicator_result_publication",
        generation_id=generation,
        published_at=now,
    )


_Upgraded = tuple[tuple[set[Any], int, int, Any], dict[str, int]]


def _results(query: Any, curated: str) -> dict[str, int]:
    return {
        table: query(f"SELECT count(*) FROM {curated}.{table}")[0][0]  # noqa: S608
        for table in _RESULT_TABLES
    }


def _stored(query: Any, curated: str, catalog: str) -> tuple[set[Any], int, int, Any]:
    kept = query(
        f"SELECT o.attribute_key, f.type_slug FROM {curated}.observation o "  # noqa: S608
        f"JOIN {curated}.feature f ON f.id = o.feature_id"
    )
    notes = query(f"SELECT count(*) FROM {curated}.observation_lineage")  # noqa: S608
    manifests = query(
        f"SELECT count(*) FROM {catalog}.loader_output_manifest"  # noqa: S608
    )
    attributes = {
        slug: json.loads(stored) if isinstance(stored, str) else stored
        for slug, stored in query(
            f"SELECT type_slug, attributes_json FROM {curated}.feature"  # noqa: S608
        )
    }
    return {tuple(r) for r in kept}, notes[0][0], manifests[0][0], attributes


def _upgraded_duckdb(tmp_path: Path) -> _Upgraded:
    import duckdb  # noqa: TID251 - this test builds the earlier schema itself

    from ghsci.storage.duckdb.backend import _PROJECT_MIGRATIONS
    from ghsci.storage.duckdb.migrations import MigrationRunner

    before = tmp_path / "before"
    before.mkdir()
    for path in _PROJECT_MIGRATIONS.glob("*.sql"):
        if path.name < "0020":
            shutil.copy(path, before)
    con = duckdb.connect(":memory:")
    MigrationRunner(con).apply_directory(before)
    _seed(
        lambda sql, params: con.execute(sql.replace("%s", "?"), params),
        "curated",
        "catalog",
        None,
    )

    def query(sql: str) -> Any:
        return con.execute(sql).fetchall()

    assert set(_results(query, "curated").values()) == {1, 2}
    MigrationRunner(con).apply_directory(_PROJECT_MIGRATIONS)
    return _stored(query, "curated", "catalog"), _results(query, "curated")


def _upgraded_postgres(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Upgraded:
    """A deployment made without 0027, which then boots again."""
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    import psycopg

    from ghsci_server.storage_postgres import PostgresBackend, _connection

    schema = _unique_schema(tmp_path)
    curated, catalog = f"{schema}_curated", f"{schema}_catalog"
    earlier = [name for name in _connection._MIGRATIONS if name < "0027"]
    discover = _connection.discover_migrations
    with monkeypatch.context() as patched:
        patched.setattr(_connection, "_MIGRATIONS", tuple(earlier))
        patched.setattr(
            _connection,
            "discover_migrations",
            lambda directory: [m for m in discover(directory) if m.id in earlier],
        )
        handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        project = str(open_project(handle, ProjectId(uuid4())).project_id)
        with psycopg.connect(dsn) as conn:
            extension = conn.execute(
                "SELECT extnamespace::regnamespace::text FROM pg_extension "
                "WHERE extname = 'postgis'"
            ).fetchone()
            assert extension is not None
            conn.execute(f"SET search_path TO {schema}, {extension[0]}")
            _seed(conn.execute, curated, catalog, project)
        handle.close()
        handle = PostgresBackend(dsn=dsn, schema=schema)
        with psycopg.connect(dsn) as conn:

            def query(sql: str) -> Any:
                return conn.execute(sql).fetchall()

            return _stored(query, curated, catalog), _results(query, curated)
    finally:
        handle.drop_schemas()
        handle.close()


def test_a_handle_without_a_deployment_refuses_to_write(
    backend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    monkeypatch.setattr(backend.grid_layers, "_directory", None)

    assert backend.grid_layers.digest("k") is None
    assert backend.grid_layers.prune(()) == 0
    with pytest.raises(RuntimeError, match="artifact folder"):
        write_layer(backend, "k", {a: 1.0})


def test_the_folder_goes_with_the_project(home: Any, backend: Any) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "k", {a: 1.0})
    project = backend.project_id
    lifecycle: ProjectLifecycle = home.project_lifecycle

    home.close_project_backend(project)
    home.reset_project(project)

    again = home.open_project_backend(project).grid_layers
    assert again.grid() is None and again.input("k") is None
    assert not (lifecycle.grid_dir(project)).exists()
