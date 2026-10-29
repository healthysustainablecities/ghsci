"""A direct and composite extension need definitions, tests and imports only."""

import importlib.util
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.indicators import (
    IndicatorContext,
    IndicatorRegistry,
    IndicatorWorker,
    IndicatorWorkerError,
    planner,
    registry,
)
from ghsci.indicators.metrics import metric_publications
from ghsci.storage.ids import ConfigSnapshotId, IndicatorResultSetId, ProjectId, TaskId
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.testing.indicators import evaluate_indicator
from tests._support.duckdb_backend import duckdb_backend
from tests.integration.test_indicator_worker_m10_4a import _now, _seed_minimal_project

pytestmark = pytest.mark.integration


@pytest.fixture
def examples(monkeypatch):
    local = IndicatorRegistry()
    monkeypatch.setattr(registry, "indicator_registry", local)
    monkeypatch.setattr(planner, "indicator_registry", local)
    # The equivalent of two explicit registration imports. Load fresh so each
    # test owns its registry and does not alter the production builtin catalog.
    modules = []
    for name in ("authoring_direct", "authoring_composite"):
        path = Path(__file__).parents[1] / "fixtures/indicators" / f"{name}.py"
        spec = importlib.util.spec_from_file_location(
            f"tests.fixtures.indicators.{name}", path
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        modules.append(module)
    return local, modules


def test_examples_are_testable_without_a_backend(examples, tmp_path):
    local, (direct, composite) = examples
    fid = uuid4()
    ctx = IndicatorContext(
        project_id=ProjectId(uuid4()),
        task_id=TaskId(uuid4()),
        result_set_id=IndicatorResultSetId(uuid4()),
        indicator_slug="example_scaled_population",
        code_version="test",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        work_dir=tmp_path,
        artifacts_dir=tmp_path,
    )
    rows = evaluate_indicator(
        direct.scaled_population, context=ctx, inputs={"population": {fid: 3.0}}
    )
    assert [r.value for r in rows] == [6.0]
    rows = evaluate_indicator(
        composite.population_plus_one, context=ctx, inputs={"upstream": {fid: 6.0}}
    )
    assert [r.value for r in rows] == [7.0]
    with pytest.raises(IndicatorWorkerError):
        evaluate_indicator(
            direct.scaled_population,
            context=ctx,
            inputs={"population": {fid: 3.0}},
            parameters={"factor": -1},
        )
    assert set(metric_publications(local)) == {"example_scaled_population"}


def test_examples_schedule_compute_and_reuse_without_engine_changes(examples, tmp_path):
    local, _ = examples
    with duckdb_backend(tmp_path) as backend:
        project_id, snapshot_id = ProjectId(uuid4()), ConfigSnapshotId(uuid4())
        pb = backend.open_project_backend(project_id)
        _, _, cells, _, source_id, run_id = _seed_minimal_project(pb)
        pb.observation.bulk_upsert_current_observations(
            [
                ObservationWrite(
                    feature_id=cell.id,
                    attribute_key="population_total",
                    value_type="numeric",
                    value_numeric=3.0,
                    source_id=source_id,
                    ingestion_run_id=run_id,
                    valid_from=_now(),
                )
                for cell in cells
            ]
        )
        pb.indicator_catalog.sync(local.to_manifest())
        slugs = planner._resolve_schedulable_indicator_slugs(
            loader_classes=[], project_backend=pb
        )
        assert slugs == ["example_scaled_population", "example_population_plus_one"]
        worker = IndicatorWorker(
            project_backend=pb,
            project_id=project_id,
            config_snapshot_id=snapshot_id,
            registry=local,
            scratch_dir=tmp_path,
        )
        sets: dict[str, Any] = {}
        for slug in slugs:
            result = worker.run_indicator(
                slug, upstream_result_sets={s: r.id for s, r in sets.items()}
            )
            sets[slug] = result
        assert [
            r.value_numeric
            for r in pb.indicator_result.list_results(sets[slugs[-1]].id)
        ] == [7.0, 7.0]
        assert worker.run_indicator(slugs[0]).id == sets[slugs[0]].id
