"""Sample-grain results are computed, consumed, and never written to disk.

The load-bearing claim of ``indicators/_ephemeral.py`` is that this is a
*persistence* change and not a science one, so the central test here is an A/B:
run the same chain with the intermediate persisted and with it ephemeral, and
require the grid-grain outputs to be equal. Everything else guards the two ways
the shortcut could go wrong — a consumer served an empty container, or an
intermediate silently reappearing as a published surface.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import IndicatorWorker, indicator_registry
from ghsci.indicators._ephemeral import (
    EPHEMERAL_LINEAGE_KEY,
    EphemeralValuesUnavailableError,
)
from ghsci.indicators.decorator import indicator
from ghsci.indicators.idl import (
    IndicatorContext,
    IndicatorResultInput,
    IndicatorResultRow,
    ObservationInput,
)
from ghsci.storage.ids import ConfigSnapshotId, ProjectId
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.duckdb_backend import duckdb_backend
from tests._support.indicator_results import stored_values
from tests.integration.test_indicator_worker_m10_4a import (
    _now,
    _seed_minimal_project,
)

pytestmark = pytest.mark.integration

_SP_SLUG = "eph_sp_metric"
_ROLLUP_SLUG = "eph_grid_mean"
_ROLLUP_ROWS_SLUG = "eph_grid_mean_rows"

# Deliberately not round: a mean over these lands on a value whose decimal
# expansion is not exact in binary, so "persisted and ephemeral agree" is a
# claim about the arithmetic and not just about integers surviving a round trip.
_METRIC_VALUES = (4.1, 6.7, 10.3, 20.9)


@pytest.fixture(autouse=True)
def _restore_indicator_registry() -> Iterator[None]:
    snapshot = dict(indicator_registry._kernels)  # noqa: SLF001
    try:
        yield
    finally:
        indicator_registry._kernels.clear()  # noqa: SLF001
        indicator_registry._kernels.update(snapshot)  # noqa: SLF001


@pytest.fixture
def project_backend(
    tmp_path: Path,
) -> Iterator[tuple[Any, ProjectId, ConfigSnapshotId]]:
    project_id = ProjectId(uuid4())
    snapshot_id = ConfigSnapshotId(uuid4())
    with duckdb_backend(tmp_path) as backend:
        yield backend.open_project_backend(project_id), project_id, snapshot_id


def _register_chain(storage: str = "intermediate") -> None:
    """A sample-grain producer and the two shapes a grid rollup reads it in."""
    indicator_registry.clear()

    @indicator(
        slug=_SP_SLUG,
        name="sample point metric",
        computation_kind="direct",
        result_grain="sample_point",
        result_storage=storage,
        value_type="numeric",
        unit="x",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "obs": ObservationInput(
                attribute_key="metric", feature_type_slug="sample_point"
            ),
        },
    )
    def sp_metric(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for obs in inputs["obs"]:
            yield IndicatorResultRow(
                feature_id=obs.feature_id, value=float(obs.value_numeric or 0.0)
            )

    @indicator(
        slug=_ROLLUP_SLUG,
        name="grid mean",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="mean",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            "vals": IndicatorResultInput(
                dependency_indicator_slug=_SP_SLUG,
                grouped_by="grid_cell",
                aggregation="mean",
            ),
        },
    )
    def grid_mean(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for parent_id, value in inputs["vals"].items():
            yield IndicatorResultRow(feature_id=parent_id, value=float(value))

    @indicator(
        slug=_ROLLUP_ROWS_SLUG,
        name="grid mean over rows",
        computation_kind="composite",
        result_grain="grid_cell",
        value_type="numeric",
        unit="mean",
        valid_min=0.0,
        valid_max=10000.0,
        aggregation_method="mean",
        inputs={
            # The other legal grouped shape: no declared aggregation, so the
            # kernel receives dict[parent, list[row]] and reduces it itself.
            "vals": IndicatorResultInput(
                dependency_indicator_slug=_SP_SLUG, grouped_by="grid_cell"
            ),
        },
    )
    def grid_mean_rows(
        ctx: IndicatorContext, inputs: dict, params: Any
    ) -> Iterable[IndicatorResultRow]:
        for parent_id, rows in inputs["vals"].items():
            values = [
                float(r.value_numeric) for r in rows if r.value_numeric is not None
            ]
            if values:
                yield IndicatorResultRow(
                    feature_id=parent_id, value=sum(values) / len(values)
                )


def _seed(
    backend: Any, storage: str = "intermediate"
) -> tuple[list[Any], list[Any], Any]:
    _grid_type, _sp_type, grids, sps, src_id, run_id = _seed_minimal_project(backend)
    backend.observation.write_current_observations(
        [
            ObservationWrite(
                feature_id=sps[i].id,
                attribute_key="metric",
                value_type="numeric",
                value_numeric=_METRIC_VALUES[i],
                source_id=src_id,
                ingestion_run_id=run_id,
                valid_from=_now(),
            )
            for i in range(4)
        ]
    )
    _register_chain(storage)
    backend.indicator_catalog.sync(indicator_registry.to_manifest())
    return grids, sps, run_id


def _worker(backend: Any, project_id: ProjectId, snap_id: ConfigSnapshotId) -> Any:
    return IndicatorWorker(
        project_backend=backend,
        project_id=project_id,
        config_snapshot_id=snap_id,
        registry=indicator_registry,
        scratch_dir=Path("/tmp"),
    )


def _values(backend: Any, rs: Any) -> dict[Any, float | None]:
    return stored_values(backend, rs)


# ---- the intermediate itself -------------------------------------------


@pytest.mark.parametrize("storage", ["persisted", "intermediate"])
@pytest.mark.parametrize("transport", ["rows", "batch"])
@pytest.mark.parametrize("fault", ["duplicate", "missing"])
def test_invalid_feature_outputs_never_complete_successfully(
    project_backend,
    monkeypatch,
    storage,
    transport,
    fault,
):
    from ghsci.indicators import IndicatorResultBatch, IndicatorWorkerError
    from ghsci.storage.errors import NotFoundError, PreconditionFailedError

    backend, project_id, snapshot_id = project_backend
    _, points, _ = _seed(backend)
    spec = indicator_registry.get_spec(_SP_SLUG).model_copy(
        update={"result_storage": storage}
    )
    ids = [points[0].id, points[0].id if fault == "duplicate" else uuid4()]

    def bad_kernel(ctx, inputs, params):
        if transport == "batch":
            return IndicatorResultBatch(feature_ids=ids, values=[1, 2])
        return [
            IndicatorResultRow(feature_id=fid, value=value)
            for fid, value in zip(ids, [1, 2], strict=True)
        ]

    bad_kernel.__indicator_spec__ = spec
    monkeypatch.setitem(indicator_registry._kernels, _SP_SLUG, bad_kernel)
    expected = (
        NotFoundError
        if fault == "missing"
        else (PreconditionFailedError, IndicatorWorkerError)
    )
    with pytest.raises(expected):
        _worker(backend, project_id, snapshot_id).run_indicator(_SP_SLUG)
    assert (
        backend.indicator_result.find_latest_succeeded_result_set(
            indicator_slug=_SP_SLUG, scenario_id=None, network_mode=None
        )
        is None
    )


def test_sample_grain_result_set_succeeds_while_writing_no_rows(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    backend, project_id, snap_id = project_backend
    _seed(backend)

    rs = _worker(backend, project_id, snap_id).run_indicator(_SP_SLUG)

    assert rs.status == "succeeded"
    assert backend.indicator_result.list_results(rs.id) == []
    # Rowless *by design* has to be distinguishable from "computed nothing",
    # or every later reader has to guess which one it is looking at.
    assert rs.lineage_json[EPHEMERAL_LINEAGE_KEY] == "sample_point"
    assert rs.lineage_json["ephemeral_row_count"] == 4


# ---- the claim: same numbers ------------------------------------------


@pytest.mark.parametrize("rollup_slug", [_ROLLUP_SLUG, _ROLLUP_ROWS_SLUG])
def test_grid_values_are_identical_persisted_or_ephemeral(
    tmp_path: Path,
    rollup_slug: str,
) -> None:
    """The whole point of the change, stated as an equality.

    Two projects, same seed, same kernels — one keeps the sample-grain rows and
    aggregates them in SQL, the other holds them in memory and aggregates them
    in Python. Exact equality, not ``approx``: a mean of the same four floats
    in the same order is the same float, and a tolerance here would hide
    precisely the drift this test exists to catch.
    """
    outputs: list[dict[str, float | None]] = []
    for storage in ("persisted", "intermediate"):
        project_id = ProjectId(uuid4())
        with duckdb_backend(tmp_path / storage) as db:
            backend = db.open_project_backend(project_id)
            grids, _sps, _run = _seed(backend, storage)
            worker = _worker(backend, project_id, ConfigSnapshotId(uuid4()))
            worker.run_indicator(_SP_SLUG)
            rs = worker.run_indicator(rollup_slug)
            by_cell = _values(backend, rs)
            # Keyed by the stable source_record_ref, not the per-project uuid.
            outputs.append(
                {f"cell-{i + 1}": by_cell[grid.id] for i, grid in enumerate(grids)}
            )

    persisted, ephemeral = outputs
    assert ephemeral == persisted
    # Guard against the test passing because both runs produced nothing.
    assert set(persisted) == {"cell-1", "cell-2"}
    assert persisted["cell-1"] == (_METRIC_VALUES[0] + _METRIC_VALUES[1]) / 2


# ---- the two ways it could go wrong ------------------------------------


def test_a_reused_intermediate_is_recomputed_for_a_consumer_that_needs_it(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """The case the lazy thunk exists for.

    A second run changes only the containment topology. The producer's own
    inputs are untouched, so the duplicate guard hands back its existing
    (rowless) result_set without running the kernel — while the consumer's
    fingerprint *does* change and it must recompute. Without the thunk it would
    aggregate an empty upstream and publish a grid of nothing.
    """
    backend, project_id, snap_id = project_backend
    grids, sps, run_id = _seed(backend)
    first = _worker(backend, project_id, snap_id)
    first_sp = first.run_indicator(_SP_SLUG)
    first.run_indicator(_ROLLUP_SLUG)

    # Move one sample point into the other cell: same values, new grouping.
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=grids[1].id,
                child_feature_id=sps[1].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run_id,
                valid_from=_now(),
            )
        ]
    )

    second = _worker(backend, project_id, snap_id)
    second_sp = second.run_indicator(_SP_SLUG)
    rs = second.run_indicator(_ROLLUP_SLUG)

    assert second_sp.id == first_sp.id, "producer should have been reused"
    by_cell = _values(backend, rs)
    assert by_cell[grids[0].id] == _METRIC_VALUES[0]
    assert (
        by_cell[grids[1].id]
        == (_METRIC_VALUES[1] + _METRIC_VALUES[2] + _METRIC_VALUES[3]) / 3
    )


def test_unavailable_intermediate_values_raise_instead_of_aggregating_nothing(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Fail closed. A consumer whose producer never ran in this run has no
    values and no way to rebuild them; returning the empty container the
    repository would have returned is the silent-wrong-answer path."""
    backend, project_id, snap_id = project_backend
    grids, sps, run_id = _seed(backend)
    _worker(backend, project_id, snap_id).run_indicator(_SP_SLUG)
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=grids[1].id,
                child_feature_id=sps[1].id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run_id,
                valid_from=_now(),
            )
        ]
    )

    # A fresh worker that runs ONLY the consumer: nothing registered the
    # producer's values or a way to recompute them.
    with pytest.raises(EphemeralValuesUnavailableError, match=_SP_SLUG):
        _worker(backend, project_id, snap_id).run_indicator(_ROLLUP_SLUG)


def test_concurrent_consumers_recompute_a_reused_intermediate_once(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
) -> None:
    """Sibling indicators of one phase run concurrently and can reach the same
    reused intermediate at the same moment. Both must get the same values, and
    the producer's kernel — a bounded Dijkstra in the real catalog — must run
    once, not once per consumer."""
    import threading

    from ghsci.indicators._ephemeral import RunScopedEphemeralResults

    store = RunScopedEphemeralResults()
    calls = 0
    started = threading.Barrier(2)

    def thunk() -> dict[Any, float | None]:
        nonlocal calls
        calls += 1
        time.sleep(0.05)  # widen the window both threads race through
        return {"a": float(calls)}

    store.put_thunk("rs-1", thunk)
    results: list[dict[Any, float | None]] = []

    def consume() -> None:
        started.wait()
        results.append(store.values_for("rs-1", slug=_SP_SLUG))

    threads = [threading.Thread(target=consume) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls == 1
    assert results == [{"a": 1.0}, {"a": 1.0}]


def test_values_route_refuses_to_serve_an_intermediate() -> None:
    """A rowless set read through ``/values`` would answer 200 with ``count: 0``
    — indistinguishable from an indicator that genuinely produced nothing."""
    from ghsci.api.routes.indicator_results import _reject_compute_intermediate
    from ghsci.storage.errors import NotFoundError

    class _Set:
        id = "rs-1"
        indicator_slug = _SP_SLUG
        lineage_json = {EPHEMERAL_LINEAGE_KEY: "sample_point"}

    with pytest.raises(NotFoundError, match=r"sample_point_results\.parquet"):
        _reject_compute_intermediate(_Set())

    class _GridSet(_Set):
        lineage_json = {EPHEMERAL_LINEAGE_KEY: "grid_cell"}

    # The per-point file holds sample points only: a grid step is in no file.
    with pytest.raises(NotFoundError, match="grid_cell compute") as refused:
        _reject_compute_intermediate(_GridSet())
    assert "parquet" not in str(refused.value)

    class _Published(_Set):
        lineage_json: dict[str, Any] = {}

    _reject_compute_intermediate(_Published())


def test_a_mean_of_an_intermediate_is_not_reported_as_a_degraded_pushdown(
    project_backend: tuple[Any, ProjectId, ConfigSnapshotId],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An intermediate has no rows for SQL to aggregate: its mean runs in Python by
    design, on every run, so it must not raise the degraded-pushdown alarm."""
    from ghsci.performance import TaskPerformanceRecorder, bind_task_performance

    backend, project_id, snap_id = project_backend
    _seed(backend)
    worker = _worker(backend, project_id, snap_id)
    worker.run_indicator(_SP_SLUG)
    recorder = TaskPerformanceRecorder()
    with bind_task_performance(recorder), caplog.at_level("WARNING"):
        worker.run_indicator(_ROLLUP_SLUG)
    counters = recorder.snapshot().counters
    assert counters["input_strategy_ephemeral_rollup"] == 1
    # The class still says where the work ran.
    assert counters["execution_class_relational_rollup_mean_python"] == 1
    assert "execution_class_mismatch" not in counters
    assert "degraded" not in caplog.text
