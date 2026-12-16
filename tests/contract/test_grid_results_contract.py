"""A result on the grid is one raster file, named by its result set (ADR 0028)."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import rasterio

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators._worker_errors import IndicatorWorkerError
from ghsci.indicators.idl import IndicatorResultBatch as KernelBatch
from ghsci.indicators.idl import IndicatorResultRow as KernelRow
from ghsci.storage import grid_layers
from ghsci.storage.errors import GridLayerUnavailable, PreconditionFailedError
from ghsci.storage.ids import ConfigSnapshotId, FeatureId
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from tests._support.backends import open_backend, open_project
from tests._support.grid import write_grid, write_layer
from tests._support.indicator_results import (
    complete_on_grid,
    open_set,
    seed_definition,
)

pytestmark = pytest.mark.contract

NOW = datetime(2026, 1, 1, tzinfo=UTC)
CELLS = {"a": (0, 0), "b": (0, 1), "c": (1, 0)}


@pytest.fixture
def home(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield b


@pytest.fixture
def backend(home: Any) -> Any:
    backend = open_project(home).backend
    seed_definition(backend)
    return backend


@pytest.fixture
def directory(home: Any, backend: Any) -> Path:
    path: Path = home.project_lifecycle.artifacts_dir(backend.project_id) / "grid"
    return path


def store(backend: Any, values: Mapping[FeatureId, float | None]) -> Any:
    """A succeeded result set holding ``values``, as the worker stores it."""
    return complete_on_grid(backend, open_set(backend).id, values)


def test_a_null_and_no_record_stay_distinct(backend: Any, directory: Path) -> None:
    a, b, _ = write_grid(backend, CELLS).values()
    result = store(backend, {a: 0.1 + 0.2, b: None})

    (path,) = directory.iterdir()
    assert path.stem == result.grid_layer_digest
    with rasterio.open(path) as src:
        assert src.read(2).tolist() == [[1, 2], [0, 0]]
    layers = backend.grid_layers
    assert layers.result_values(result) == {a: 0.1 + 0.2}
    assert layers.result_values(result, include_nulls=True) == {a: 0.1 + 0.2, b: None}


def test_a_flag_is_stored_with_its_value(backend: Any, directory: Path) -> None:
    a, b, c = write_grid(backend, CELLS).values()
    put = backend.grid_layers.put_result

    digest, _ = put([a, b, c], np.array([1.0, 2.0, math.nan]), {b: "low_coverage"})

    with rasterio.open(directory / f"{digest}.tif") as src:
        assert src.read(2).tolist() == [[1, 3], [2, 0]]
    # The flag is part of what the digest names.
    assert put([a, b, c], np.array([1.0, 2.0, math.nan]))[0] != digest


@pytest.mark.parametrize("at", ["null", "no record"])
def test_a_flag_without_a_value_is_refused(backend: Any, at: str) -> None:
    a, b, c = write_grid(backend, CELLS).values()
    values = np.array([1.0, math.nan])

    with pytest.raises(ValueError, match="flag"):
        backend.grid_layers.put_result(
            [a, b], values, {b if at == "null" else c: "suspect"}
        )


def test_a_result_set_names_its_layer_and_grid(backend: Any) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    write_layer(backend, "lst_c", {a: 1.0})
    opened = open_set(backend)
    assert (opened.grid_layer_digest, opened.grid_digest) == (None, None)
    result = store(backend, {a: 1.0})

    # The same values are the same file, whatever wrote them.
    current = backend.grid_layers.input("lst_c")
    assert result.grid_layer_digest == current.digest
    assert result.grid_digest == current.grid_digest
    assert backend.indicator_result.get_result_set(result.id) == result
    failed = backend.indicator_result.complete_result_set(
        opened.id, status="failed", completed_at=NOW
    )
    assert (failed.grid_layer_digest, failed.grid_digest) == (None, None)


@pytest.mark.parametrize("lost", ["file", "grid"])
def test_a_result_that_cannot_be_read_is_an_error(
    backend: Any, directory: Path, lost: str
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    result = store(backend, {a: 1.0})
    assert backend.grid_layers.readable([result]) == [result]

    if lost == "file":
        (directory / f"{result.grid_layer_digest}.tif").unlink()
    else:
        write_grid(backend, {"a": (5, 5)})

    assert backend.grid_layers.readable([result]) == []
    with pytest.raises(GridLayerUnavailable, match=result.indicator_slug):
        backend.grid_layers.result_values(result)


@pytest.mark.parametrize("bad", ["unknown id", "repeated id", "infinity"])
def test_a_bad_result_layer_is_refused(backend: Any, directory: Path, bad: str) -> None:
    a, b, _ = write_grid(backend, CELLS).values()
    ids, values = {
        "unknown id": ([a, FeatureId(uuid4())], [1.0, 2.0]),
        "repeated id": ([a, a], [1.0, 2.0]),
        "infinity": ([a, b], [1.0, math.inf]),
    }[bad]

    with pytest.raises(ValueError):
        backend.grid_layers.put_result(ids, np.array(values))

    assert not directory.exists() or list(directory.iterdir()) == []


def test_a_row_on_a_square_is_refused(backend: Any) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    rs = open_set(backend)
    row = IndicatorResultRow(
        result_set_id=rs.id,
        feature_id=a,
        value_type="numeric",
        value_numeric=1.0,
        computed_at=NOW,
    )

    with pytest.raises(PreconditionFailedError, match="grid"):
        backend.indicator_result.write_indicator_results(rs.id, [row])

    assert backend.indicator_result.list_results(rs.id) == []


def test_pruning_keeps_a_file_another_result_names(
    backend: Any, directory: Path
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    layers = backend.grid_layers
    write_layer(backend, "lst_c", {a: 1.0})
    shared = store(backend, {a: 1.0})  # the input's file too
    old, new = store(backend, {a: 2.0}), store(backend, {a: 2.0})
    alone = store(backend, {a: 3.0})
    assert len(list(directory.iterdir())) == 3

    # Only the newest set of the indicator is kept: ``alone``.
    backend.indicator_result.prune_result_history(ephemeral_slugs_to_grain={})
    assert layers.prune() == 1  # the file ``old`` and ``new`` shared

    assert old.grid_layer_digest == new.grid_layer_digest
    assert {p.stem for p in directory.iterdir()} == {
        shared.grid_layer_digest,
        alone.grid_layer_digest,
    }
    # The input goes; the same file stays while a result names it.
    last = store(backend, {a: 1.0})
    layers.retire(["lst_c"])
    assert layers.prune() == 0
    assert layers.result_values(last) == {a: 1.0}


# ---- through the worker ----------------------------------------------------

SLUG = "grid_area_sqkm"


@pytest.fixture
def run(backend: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run ``grid_area_sqkm`` with a kernel that returns the given rows or batch."""
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    kernels = dict(indicator_registry._kernels)
    monkeypatch.setattr(indicator_registry, "_kernels", kernels)
    kernel = kernels[SLUG]

    def run(rows: Any) -> Any:
        def fixed(*_: Any) -> Any:
            if isinstance(rows, KernelBatch):
                return rows
            return [
                KernelRow(
                    feature_id=fid,
                    value=value,
                    quality_flag="null" if value is None else "ok",
                )
                for fid, value in rows
            ]

        fixed.__indicator_spec__ = kernel.__indicator_spec__  # type: ignore[attr-defined]
        kernels[SLUG] = fixed
        return IndicatorWorker(
            project_backend=backend,
            project_id=backend.project_id,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            registry=indicator_registry,
            scratch_dir=tmp_path / "scratch",
            code_version="test",
        ).run_indicator(SLUG)

    return run


def test_the_worker_stores_a_grid_result_as_a_layer(backend: Any, run: Any) -> None:
    a, b, _ = write_grid(backend, CELLS).values()

    result = run([(a, 2.0), (b, None)])

    assert result.status == "succeeded"
    stored = backend.grid_layers.result_values(result, include_nulls=True)
    assert stored == {a: 2.0, b: None}
    assert backend.indicator_result.list_results(result.id) == []
    assert run([(a, 5.0)]).id == result.id  # reused


@pytest.mark.parametrize("shape", ["rows", "batch"])
def test_a_value_out_of_range_is_stored_as_suspect(
    backend: Any, directory: Path, run: Any, shape: str
) -> None:
    a, b, c = write_grid(backend, CELLS).values()  # an area is at least 0
    values = [2.0, -1.0, None]
    if shape == "rows":
        result = run(list(zip([a, b, c], values, strict=True)))
    else:
        result = run(
            KernelBatch(
                feature_ids=[a, b, c],
                values=[2.0, -1.0, 0.0],
                quality_flag="low_coverage",
                nulls=[False, False, True],
            )
        )

    with rasterio.open(directory / f"{result.grid_layer_digest}.tif") as src:
        ok = 1 if shape == "rows" else 3
        assert src.read(2).tolist() == [[ok, 6], [2, 0]]
    stored = backend.grid_layers.result_values(result, include_nulls=True)
    assert stored == dict(zip([a, b, c], values, strict=True))


@pytest.mark.parametrize("bad", ["text", "infinite", "duplicate"])
def test_a_bad_value_on_the_grid_is_refused(
    backend: Any, directory: Path, run: Any, bad: str
) -> None:
    a, b, _ = write_grid(backend, CELLS).values()
    rows = {
        "text": [(a, "many")],
        "infinite": [(a, math.inf)],
        "duplicate": [(a, 1.0), (b, 1.0), (a, 2.0)],
    }[bad]

    with pytest.raises(IndicatorWorkerError):
        run(rows)

    assert not directory.exists() or list(directory.iterdir()) == []


def test_a_failed_layer_write_leaves_no_succeeded_result(
    backend: Any, run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, *_ = write_grid(backend, CELLS).values()

    def full(*_: Any) -> None:
        raise OSError("is the disk full?")

    with monkeypatch.context() as patched:
        patched.setattr(grid_layers, "write_grid_file", full)
        with pytest.raises(OSError, match="disk"):
            run([(a, 2.0)])

    def latest() -> Any:
        return backend.indicator_result.find_latest_succeeded_result_set(
            indicator_slug=SLUG, scenario_id=None
        )

    assert latest() is None
    result = run([(a, 2.0)])
    assert latest() == result
    assert backend.grid_layers.result_values(result) == {a: 2.0}


@pytest.mark.parametrize("damaged", [False, True])
def test_a_lost_file_is_written_again_for_the_same_result(
    backend: Any, directory: Path, run: Any, damaged: bool
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    first = run([(a, 2.0)])
    file = directory / f"{first.grid_layer_digest}.tif"
    if damaged:
        file.write_bytes(file.read_bytes()[:-100])
    else:
        file.unlink()

    assert run([(a, 2.0)]) == first
    assert backend.grid_layers.result_values(first) == {a: 2.0}


def test_a_lost_result_that_comes_out_otherwise_is_replaced(
    backend: Any, directory: Path, run: Any
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    first = run([(a, 2.0)])
    (directory / f"{first.grid_layer_digest}.tif").unlink()

    second = run([(a, 3.0)])

    assert second.id != first.id
    assert backend.grid_layers.result_values(second) == {a: 3.0}
    lost = backend.indicator_result.get_result_set(first.id)
    assert lost.status == "failed"
    assert lost.lineage_json["reason"] == "grid_layer_unavailable_recomputed"


def test_a_lost_result_stands_until_its_file_is_back(
    backend: Any, directory: Path, run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, *_ = write_grid(backend, CELLS).values()
    first = run([(a, 2.0)])
    (directory / f"{first.grid_layer_digest}.tif").unlink()

    def full(*_: Any) -> None:
        raise OSError("is the disk full?")

    with monkeypatch.context() as patched:
        patched.setattr(grid_layers, "write_grid_file", full)
        with pytest.raises(OSError, match="disk"):
            run([(a, 2.0)])

    assert backend.indicator_result.get_result_set(first.id) == first
