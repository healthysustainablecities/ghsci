"""Tier 3 — IndicatorCatalog / IndicatorResult / Report / Serving (slice 7).

Parametrized over the registered storage backends. Architectural invariants:

* IndicatorCatalog.sync is idempotent on manifest_hash; cycles raise
  ``CycleDetectedError``.
* IndicatorResult.open_result_set raises ``DuplicateRunError`` on
  ``(indicator_slug, input_fingerprint, scenario_id)`` collision while
  the prior row is in ``running``/``succeeded``.
* Opening a scenario-tagged result_set flags the scenario as
  referenced (locks ``add_delta`` against ``ScenarioImmutabilityError``).
* Report catalog/runs round-trip on both backends.
* Serving baseline + scenario reads work end-to-end.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import (
    CycleDetectedError,
    DuplicateRunError,
    NotFoundError,
    PreconditionFailedError,
    ScenarioImmutabilityError,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IndicatorResultGenerationId,
    IndicatorResultSetId,
    IngestionRunId,
    ScenarioDeltaId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
    IndicatorDependencyRow,
    IndicatorInputRow,
)
from ghsci.storage.interfaces.indicator_result import (
    IndicatorResultBatch,
    IndicatorResultRow,
)
from ghsci.storage.interfaces.report import (
    ReportDefinitionRow,
)
from ghsci.storage.interfaces.scenario import ScenarioDelta
from tests._support.backends import ingestion_run, open_backend, open_project

_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _def(slug: str, *, status: str = "active") -> IndicatorDefinitionRow:
    return IndicatorDefinitionRow(
        slug=slug,
        name=slug.title(),
        version="v1",
        status=status,
        computation_kind="direct",
        implementation_ref=f"ghsci.indicators:{slug}",
        result_grain="feature",
        value_type="numeric",
        synced_at=datetime.now(UTC),
    )


def _manifest(
    *,
    defs: list[IndicatorDefinitionRow],
    deps: list[IndicatorDependencyRow] | None = None,
    inputs: list[IndicatorInputRow] | None = None,
    h: str = "h1",
) -> CatalogManifest:
    return CatalogManifest(
        definitions=defs,
        inputs=inputs or [],
        dependencies=deps or [],
        manifest_hash=h,
    )


# ---- IndicatorCatalog -----------------------------------------------


@pytest.mark.contract
def test_indicator_sync_round_trips(project_backend: Any) -> None:
    m = _manifest(defs=[_def("pop_per_sqkm"), _def("walkability")])
    project_backend.indicator_catalog.sync(m)
    listed = project_backend.indicator_catalog.list_active()
    assert {d.slug for d in listed} == {"pop_per_sqkm", "walkability"}
    assert project_backend.indicator_catalog.get("pop_per_sqkm").slug == "pop_per_sqkm"


@pytest.mark.contract
def test_indicator_sync_idempotent_on_hash(project_backend: Any) -> None:
    m = _manifest(defs=[_def("pop_per_sqkm")], h="same")
    project_backend.indicator_catalog.sync(m)
    project_backend.indicator_catalog.sync(m)  # no-op
    assert len(project_backend.indicator_catalog.list_active()) == 1


@pytest.mark.contract
def test_indicator_dependency_cycle_rejected(project_backend: Any) -> None:
    deps = [
        IndicatorDependencyRow(indicator_slug="a", depends_on_slug="b"),
        IndicatorDependencyRow(indicator_slug="b", depends_on_slug="a"),
    ]
    m = _manifest(defs=[_def("a"), _def("b")], deps=deps)
    with pytest.raises(CycleDetectedError):
        project_backend.indicator_catalog.sync(m)


@pytest.mark.contract
def test_indicator_inputs_and_dependencies_listed(project_backend: Any) -> None:
    inputs = [
        IndicatorInputRow(
            indicator_slug="pop_per_sqkm",
            input_alias="pop",
            input_kind="observation",
            observation_attribute_key="population_total",
        )
    ]
    m = _manifest(defs=[_def("pop_per_sqkm")], inputs=inputs)
    project_backend.indicator_catalog.sync(m)
    got = project_backend.indicator_catalog.list_inputs("pop_per_sqkm")
    assert [i.input_alias for i in got] == ["pop"]


# ---- IndicatorResult ------------------------------------------------


def _seed_feature(
    backend: Any,
) -> tuple[FeatureId, FeatureTypeId, DataSourceId, IngestionRunId]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="grid_cell",
        name="Grid Cell",
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="GHS-POP",
        storage_type="raster",
        integration_role="population",
        loader="raster_grid_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    # A REAL ingestion run: feature.ingestion_run_id is a foreign key under a
    # shared schema, unenforced on DuckDB only because it has no cross-schema
    # foreign keys.
    run = ingestion_run(backend)
    [feat] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref="r1",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return feat.id, ftype.id, source.id, run


def _insert_feature(
    backend: Any,
    *,
    ftype_id: FeatureTypeId,
    source_id: DataSourceId,
    run_id: IngestionRunId,
    source_record_ref: str,
) -> FeatureId:
    [feat] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype_id,
                type_slug="grid_cell",
                source_id=source_id,
                ingestion_run_id=run_id,
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref=source_record_ref,
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return feat.id


def _seed_indicator(backend: Any) -> None:
    backend.indicator_catalog.sync(
        _manifest(defs=[_def("pop_per_sqkm")], h=f"h-{uuid4().hex[:6]}")
    )


@pytest.mark.contract
def test_open_result_set_returns_running(project_backend: Any) -> None:
    _seed_indicator(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp",
        code_version="test",
    )
    assert rs.status == "running"
    assert rs.indicator_slug == "pop_per_sqkm"


@pytest.mark.contract
def test_duplicate_result_set_rejected(project_backend: Any) -> None:
    _seed_indicator(project_backend)
    project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp1",
        code_version="test",
    )
    with pytest.raises(DuplicateRunError):
        project_backend.indicator_result.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint="fp1",
            code_version="test",
        )


@pytest.mark.contract
def test_reconcile_orphaned_indicator_result_sets(project_backend: Any) -> None:
    _seed_indicator(project_backend)
    repo = project_backend.indicator_result
    stale = repo.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-orphan",
        code_version="test",
    )

    assert repo.reconcile_orphaned() == 1
    reconciled = repo.get_result_set(stale.id)
    assert reconciled.status == "failed"
    assert reconciled.completed_at is not None
    assert reconciled.lineage_json.get("reason") == "orphaned"

    # Idempotent: no running rows remain.
    assert repo.reconcile_orphaned() == 0


def _open_set(backend: Any, *, mode: str, fp: str = "fp") -> Any:
    return backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode=mode,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint=fp,
        code_version="test",
    )


def _publish(backend: Any, *sets: Any, mode: str) -> Any:
    assert sets
    return backend.indicator_result.publish_generation(
        generation_id=IndicatorResultGenerationId(uuid4()),
        scenario_id=sets[0].scenario_id,
        network_mode=mode,
        config_snapshot_id=sets[0].config_snapshot_id,
        result_set_ids=[result_set.id for result_set in sets],
        published_at=datetime.now(UTC),
    )


@pytest.mark.contract
def test_result_sets_coexist_per_network_mode(project_backend: Any) -> None:
    """Slice 2a: same slug + same fingerprint under DIFFERENT travel modes are
    NOT duplicates — walk/bike/car results coexist via the network_mode run
    dimension. Same slug + fingerprint + mode IS still a duplicate."""
    _seed_indicator(project_backend)
    repo = project_backend.indicator_result

    walk = _open_set(project_backend, mode="walking")
    bike = _open_set(project_backend, mode="cycling")  # same fp, different mode
    assert walk.id != bike.id
    assert walk.network_mode == "walking"
    assert bike.network_mode == "cycling"

    # Same (slug, fingerprint, mode) → still a duplicate.
    with pytest.raises(DuplicateRunError):
        _open_set(project_backend, mode="walking")

    # find_active resolves per mode.
    found_walk = repo.find_active_result_set(
        indicator_slug="pop_per_sqkm",
        input_fingerprint="fp",
        scenario_id=None,
        network_mode="walking",
    )
    found_bike = repo.find_active_result_set(
        indicator_slug="pop_per_sqkm",
        input_fingerprint="fp",
        scenario_id=None,
        network_mode="cycling",
    )
    assert found_walk is not None and found_walk.id == walk.id
    assert found_bike is not None and found_bike.id == bike.id


@pytest.mark.contract
def test_find_current_succeeded_is_per_network_mode(project_backend: Any) -> None:
    """A composite/aggregation reads the upstream of its OWN mode:
    find_current_succeeded_result_set is keyed by network_mode."""
    from datetime import UTC, datetime

    _seed_indicator(project_backend)
    repo = project_backend.indicator_result
    walk = _open_set(project_backend, mode="walking", fp="a")
    bike = _open_set(project_backend, mode="cycling", fp="b")
    repo.complete_result_set(
        walk.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    repo.complete_result_set(
        bike.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    _publish(project_backend, walk, mode="walking")
    _publish(project_backend, bike, mode="cycling")

    cur_walk = repo.find_current_succeeded_result_set(
        indicator_slug="pop_per_sqkm", scenario_id=None, network_mode="walking"
    )
    cur_bike = repo.find_current_succeeded_result_set(
        indicator_slug="pop_per_sqkm", scenario_id=None, network_mode="cycling"
    )
    assert cur_walk is not None and cur_walk.id == walk.id
    assert cur_bike is not None and cur_bike.id == bike.id


@pytest.mark.contract
def test_indicator_generation_publication_is_atomic(project_backend: Any) -> None:
    """A replacement remains private until its complete manifest is swapped."""
    project_backend.indicator_catalog.sync(
        _manifest(defs=[_def("indicator_a"), _def("indicator_b")], h="generation")
    )
    repo = project_backend.indicator_result
    snapshot = ConfigSnapshotId(uuid4())

    def open_succeeded(slug: str, fingerprint: str) -> Any:
        result_set = repo.open_result_set(
            indicator_slug=slug,
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            network_mode="walking",
            config_snapshot_id=snapshot,
            parameters_hash="h",
            parameters_json={},
            input_fingerprint=fingerprint,
            code_version="test",
        )
        repo.complete_result_set(
            result_set.id, status="succeeded", completed_at=datetime.now(UTC)
        )
        return result_set

    old_a = open_succeeded("indicator_a", "old-a")
    old_b = open_succeeded("indicator_b", "old-b")
    first = repo.publish_generation(
        generation_id=IndicatorResultGenerationId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=snapshot,
        result_set_ids=[old_a.id, old_b.id],
        published_at=datetime.now(UTC),
    )
    assert set(first.result_set_ids) == {"indicator_a", "indicator_b"}

    new_a = open_succeeded("indicator_a", "new-a")
    new_b = repo.open_result_set(
        indicator_slug="indicator_b",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=snapshot,
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="new-b",
        code_version="test",
    )

    # A partial or invalid generation cannot disturb the published pair.
    with pytest.raises(PreconditionFailedError):
        repo.publish_generation(
            generation_id=IndicatorResultGenerationId(uuid4()),
            scenario_id=None,
            network_mode="walking",
            config_snapshot_id=snapshot,
            result_set_ids=[new_a.id, new_b.id],
            published_at=datetime.now(UTC),
        )
    assert (
        repo.find_current_succeeded_result_set(
            indicator_slug="indicator_a", scenario_id=None, network_mode="walking"
        ).id
        == old_a.id
    )
    assert (
        repo.find_current_succeeded_result_set(
            indicator_slug="indicator_b", scenario_id=None, network_mode="walking"
        ).id
        == old_b.id
    )

    repo.complete_result_set(
        new_b.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    generation_id = IndicatorResultGenerationId(uuid4())
    replacement = repo.publish_generation(
        generation_id=generation_id,
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=snapshot,
        result_set_ids=[new_a.id, new_b.id],
        published_at=datetime.now(UTC),
    )
    assert replacement.id == generation_id
    assert (
        repo.find_current_succeeded_result_set(
            indicator_slug="indicator_a", scenario_id=None, network_mode="walking"
        ).id
        == new_a.id
    )
    assert (
        repo.find_current_succeeded_result_set(
            indicator_slug="indicator_b", scenario_id=None, network_mode="walking"
        ).id
        == new_b.id
    )

    # Exact retry is idempotent and retains the same immutable manifest.
    retried = repo.publish_generation(
        generation_id=generation_id,
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=snapshot,
        result_set_ids=[new_b.id, new_a.id],
        published_at=datetime.now(UTC),
    )
    assert retried.result_set_ids == replacement.result_set_ids


@pytest.mark.contract
def test_write_results_and_complete(project_backend: Any) -> None:
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp2",
        code_version="test",
    )
    n = project_backend.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=42.0,
                computed_at=datetime.now(UTC),
            )
        ],
    )
    assert n == 1
    rows = project_backend.indicator_result.list_results(rs.id)
    assert len(rows) == 1 and rows[0].value_numeric == 42.0
    completed = project_backend.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    assert completed.status == "succeeded"


@pytest.mark.contract
def test_write_columnar_batch_and_complete(project_backend: Any) -> None:
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = _open_set(project_backend, mode="walking", fp="columnar")
    completed = project_backend.indicator_result.write_batch_and_complete(
        rs.id,
        IndicatorResultBatch(
            result_set_id=rs.id,
            feature_ids=[feat_id],
            values=[42.0],
            value_type="numeric",
            unit="count",
            quality_flags="ok",
            confidence=None,
            lineage_json={"execution": "columnar"},
            computed_at=datetime.now(UTC),
        ),
        completed_at=datetime.now(UTC),
    )
    assert completed.status == "succeeded"
    rows = project_backend.indicator_result.list_results(rs.id)
    assert len(rows) == 1
    assert rows[0].value_numeric == 42.0
    assert rows[0].lineage_json == {"execution": "columnar"}


@pytest.mark.contract
def test_columnar_batch_rejects_an_unknown_feature_id(project_backend: Any) -> None:
    """The existence check is the only thing refusing a result for a feature
    that is not there: neither engine has a foreign key on ``feature_id``. One
    bad id fails the whole batch, and nothing is written."""
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = _open_set(project_backend, mode="walking", fp="columnar-unknown")
    with pytest.raises(NotFoundError):
        project_backend.indicator_result.write_batch_and_complete(
            rs.id,
            IndicatorResultBatch(
                result_set_id=rs.id,
                feature_ids=[feat_id, FeatureId(uuid4())],
                values=[1.0, 2.0],
                value_type="numeric",
                unit="count",
                quality_flags="ok",
                confidence=None,
                lineage_json={},
                computed_at=datetime.now(UTC),
            ),
            completed_at=datetime.now(UTC),
        )
    assert project_backend.indicator_result.list_results(rs.id) == []


@pytest.mark.contract
def test_write_indicator_results_rejects_duplicate_feature_ids(
    project_backend: Any,
) -> None:
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-dup-feature",
        code_version="test",
    )
    row = IndicatorResultRow(
        result_set_id=rs.id,
        feature_id=feat_id,
        value_type="numeric",
        value_numeric=42.0,
        computed_at=datetime.now(UTC),
    )

    with pytest.raises(PreconditionFailedError, match="duplicate feature_id"):
        project_backend.indicator_result.write_indicator_results(rs.id, [row, row])

    assert project_backend.indicator_result.list_results(rs.id) == []


@pytest.mark.contract
def test_write_results_and_complete_streams_chunks(
    project_backend: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ghsci.storage.duckdb.indicator_result as indicator_result_module

    _seed_indicator(project_backend)
    feat_1, ftype_id, source_id, run_id = _seed_feature(project_backend)
    feat_2 = _insert_feature(
        project_backend,
        ftype_id=ftype_id,
        source_id=source_id,
        run_id=run_id,
        source_record_ref="r2",
    )
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-stream",
        code_version="test",
    )
    monkeypatch.setattr(indicator_result_module, "_RESULT_WRITE_CHUNK_SIZE", 1)

    def rows() -> Iterator[IndicatorResultRow]:
        for feat_id, value in ((feat_1, 10.0), (feat_2, 20.0)):
            yield IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=value,
                computed_at=datetime.now(UTC),
            )

    completed = project_backend.indicator_result.write_results_and_complete(
        rs.id,
        rows(),
        completed_at=datetime.now(UTC),
    )

    assert completed.status == "succeeded"
    stored = project_backend.indicator_result.list_results(rs.id)
    assert sorted(r.value_numeric for r in stored) == [10.0, 20.0]


@pytest.mark.contract
def test_write_results_and_complete_rejects_duplicate_feature_ids_across_chunks(
    project_backend: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ghsci.storage.duckdb.indicator_result as indicator_result_module

    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-stream-dup",
        code_version="test",
    )
    monkeypatch.setattr(indicator_result_module, "_RESULT_WRITE_CHUNK_SIZE", 1)

    def rows() -> Iterator[IndicatorResultRow]:
        for value in (10.0, 20.0):
            yield IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=value,
                computed_at=datetime.now(UTC),
            )

    with pytest.raises(PreconditionFailedError, match="duplicate feature_id"):
        project_backend.indicator_result.write_results_and_complete(
            rs.id,
            rows(),
            completed_at=datetime.now(UTC),
        )

    assert project_backend.indicator_result.list_results(rs.id) == []


@pytest.mark.contract
def test_scenario_tagged_result_set_locks_scenario(project_backend: Any) -> None:
    """Opening a scenario-tagged result_set flags the scenario as
    referenced; subsequent ``add_delta`` raises
    ``ScenarioImmutabilityError``."""
    _seed_indicator(project_backend)
    sid = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_project_id,
        name="lock-me",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=sid,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-scn",
        code_version="test",
    )
    with pytest.raises(ScenarioImmutabilityError):
        project_backend.scenario.add_delta(
            sid,
            ScenarioDelta(
                id=ScenarioDeltaId(uuid4()),
                scenario_id=sid,
                delta_kind="feature_remove",
                target_feature_id=FeatureId(uuid4()),
                created_at=datetime.now(UTC),
            ),
        )


# ---- Report ---------------------------------------------------------


@pytest.mark.contract
def test_report_catalog_round_trips(project_backend: Any) -> None:
    defs = [
        ReportDefinitionRow(
            slug="policy",
            name="Policy Report",
            output_kind="pdf",
            languages_supported=["en"],
            synced_at=datetime.now(UTC),
        )
    ]
    project_backend.report_catalog.sync(defs)
    listed = project_backend.report_catalog.list_active()
    assert [d.slug for d in listed] == ["policy"]


@pytest.mark.contract
def test_indicator_result_quality_flag_null_path(project_backend: Any) -> None:
    """``quality_flag='null'`` exempts the row from the value-column-
    union check; verify both backends accept it."""
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-null",
        code_version="test",
    )
    project_backend.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                quality_flag="null",
                computed_at=datetime.now(UTC),
            )
        ],
    )
    rows = project_backend.indicator_result.list_results(rs.id)
    assert len(rows) == 1
    assert rows[0].quality_flag == "null"
    assert rows[0].value_numeric is None


@pytest.mark.contract
def test_report_run_with_output_asset_id(project_backend: Any) -> None:
    """complete_report_run accepts and round-trips output_asset_id."""
    from ghsci.storage.ids import FileAssetId

    project_backend.report_catalog.sync(
        [
            ReportDefinitionRow(
                slug="policy",
                name="Policy",
                output_kind="pdf",
                languages_supported=["en"],
                synced_at=datetime.now(UTC),
            )
        ]
    )
    run = project_backend.report_run.open_report_run(
        report_slug="policy",
        task_run_id=TaskId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        language="en",
        parameters_json={},
    )
    # A REAL registered asset, not a fabricated uuid: output_asset_id
    # carries a foreign key to catalog.file_asset on Postgres, and the
    # future report worker stores the artifact before referencing it.
    asset_id = FileAssetId(
        project_backend.file_asset.register_file_asset(
            source_id=None,
            ingestion_run_id=None,
            zone="standardized",
            storage_uri="file:///tmp/policy-report.pdf",
            format="pdf",
        ).id
    )
    completed = project_backend.report_run.complete_report_run(
        run.id,
        status="succeeded",
        completed_at=datetime.now(UTC),
        output_asset_id=asset_id,
    )
    assert completed.output_asset_id == asset_id
    assert project_backend.report_run.get(run.id).output_asset_id == asset_id


@pytest.mark.contract
def test_report_run_lifecycle(project_backend: Any) -> None:
    project_backend.report_catalog.sync(
        [
            ReportDefinitionRow(
                slug="policy",
                name="Policy Report",
                output_kind="pdf",
                languages_supported=["en"],
                synced_at=datetime.now(UTC),
            )
        ]
    )
    run = project_backend.report_run.open_report_run(
        report_slug="policy",
        task_run_id=TaskId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        language="en",
        parameters_json={},
    )
    assert run.status == "running"
    completed = project_backend.report_run.complete_report_run(
        run.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    assert completed.status == "succeeded"
    listed = project_backend.report_run.list_runs()
    assert {r.id for r in listed} == {run.id}


# ---- Serving --------------------------------------------------------


@pytest.mark.contract
def test_serving_features_baseline(project_backend: Any) -> None:
    _seed_feature(project_backend)
    rows = project_backend.serving.list_features()
    assert len(rows) == 1
    assert rows[0].type_slug == "grid_cell"


@pytest.mark.contract
def test_serving_indicator_results_baseline(project_backend: Any) -> None:
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-srv",
        code_version="test",
    )
    project_backend.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=10.0,
                computed_at=datetime.now(UTC),
            )
        ],
    )
    project_backend.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    _publish(project_backend, rs, mode="walking")
    rows = project_backend.serving.list_current_indicator_results(
        indicator_slug="pop_per_sqkm", network_mode="walking"
    )
    assert {r.feature_id for r in rows} == {feat_id}
    assert rows[0].value_numeric == 10.0
    assert rows[0].network_mode == "walking"


@pytest.mark.contract
def test_serving_indicator_results_pagination(project_backend: Any) -> None:
    """Cursor + limit interaction (regression for slice-7 review bug:
    LIMIT was applied before cursor slice, short-paging silently)."""
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    rs = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-pag",
        code_version="test",
    )
    project_backend.indicator_result.write_indicator_results(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=10.0,
                computed_at=datetime.now(UTC),
            )
        ],
    )
    project_backend.indicator_result.complete_result_set(
        rs.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    _publish(project_backend, rs, mode="walking")

    # limit=10 alone returns the row.
    rows = project_backend.serving.list_current_indicator_results(
        indicator_slug="pop_per_sqkm", network_mode="walking", limit=10
    )
    assert len(rows) == 1

    # cursor past the only row returns empty.
    rows = project_backend.serving.list_current_indicator_results(
        indicator_slug="pop_per_sqkm", network_mode="walking", cursor=str(feat_id)
    )
    assert rows == []


@pytest.mark.contract
def test_serving_indicator_results_are_filtered_by_network_mode(
    project_backend: Any,
) -> None:
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    repo = project_backend.indicator_result

    for mode, value in (("walking", 10.0), ("cycling", 20.0)):
        rs = repo.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            network_mode=mode,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint="fp-mode",
            code_version="test",
        )
        repo.write_indicator_results(
            rs.id,
            [
                IndicatorResultRow(
                    result_set_id=rs.id,
                    feature_id=feat_id,
                    value_type="numeric",
                    value_numeric=value,
                    computed_at=datetime.now(UTC),
                )
            ],
        )
        repo.complete_result_set(
            rs.id, status="succeeded", completed_at=datetime.now(UTC)
        )
        _publish(project_backend, rs, mode=mode)

    walking = project_backend.serving.list_current_indicator_results(
        indicator_slug="pop_per_sqkm", network_mode="walking"
    )
    cycling = project_backend.serving.list_current_indicator_results(
        indicator_slug="pop_per_sqkm", network_mode="cycling"
    )

    assert [r.value_numeric for r in walking] == [10.0]
    assert [r.network_mode for r in walking] == ["walking"]
    assert [r.value_numeric for r in cycling] == [20.0]
    assert [r.network_mode for r in cycling] == ["cycling"]


@pytest.mark.contract
def test_serving_indicator_compare_baseline_vs_scenario(
    project_backend: Any,
) -> None:
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)

    # Baseline run.
    rs_b = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-cmp-b",
        code_version="test",
    )
    project_backend.indicator_result.write_indicator_results(
        rs_b.id,
        [
            IndicatorResultRow(
                result_set_id=rs_b.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=10.0,
                computed_at=datetime.now(UTC),
            )
        ],
    )
    project_backend.indicator_result.complete_result_set(
        rs_b.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    _publish(project_backend, rs_b, mode="walking")

    # Scenario run.
    sid = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_project_id,
        name="cmp",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    rs_s = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=sid,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-cmp-s",
        code_version="test",
    )
    project_backend.indicator_result.write_indicator_results(
        rs_s.id,
        [
            IndicatorResultRow(
                result_set_id=rs_s.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=25.0,
                computed_at=datetime.now(UTC),
            )
        ],
    )
    project_backend.indicator_result.complete_result_set(
        rs_s.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    _publish(project_backend, rs_s, mode="walking")

    rows = project_backend.serving.list_indicator_compare(
        indicator_slug="pop_per_sqkm", scenario_id=sid, network_mode="walking"
    )
    assert len(rows) == 1
    assert rows[0].baseline_value_numeric == 10.0
    assert rows[0].scenario_value_numeric == 25.0
    assert rows[0].delta_numeric == 15.0


@pytest.mark.contract
def test_serving_indicator_compare_is_filtered_by_network_mode(
    project_backend: Any,
) -> None:
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    sid = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_project_id,
        name="mode-cmp",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    repo = project_backend.indicator_result

    for mode, baseline, scenario in (
        ("walking", 10.0, 15.0),
        ("cycling", 100.0, 140.0),
    ):
        rs_b = repo.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            network_mode=mode,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint=f"fp-cmp-b-{mode}",
            code_version="test",
        )
        repo.write_indicator_results(
            rs_b.id,
            [
                IndicatorResultRow(
                    result_set_id=rs_b.id,
                    feature_id=feat_id,
                    value_type="numeric",
                    value_numeric=baseline,
                    computed_at=datetime.now(UTC),
                )
            ],
        )
        repo.complete_result_set(
            rs_b.id, status="succeeded", completed_at=datetime.now(UTC)
        )
        _publish(project_backend, rs_b, mode=mode)

        rs_s = repo.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=sid,
            network_mode=mode,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint=f"fp-cmp-s-{mode}",
            code_version="test",
        )
        repo.write_indicator_results(
            rs_s.id,
            [
                IndicatorResultRow(
                    result_set_id=rs_s.id,
                    feature_id=feat_id,
                    value_type="numeric",
                    value_numeric=scenario,
                    computed_at=datetime.now(UTC),
                )
            ],
        )
        repo.complete_result_set(
            rs_s.id, status="succeeded", completed_at=datetime.now(UTC)
        )
        _publish(project_backend, rs_s, mode=mode)

    walking = project_backend.serving.list_indicator_compare(
        indicator_slug="pop_per_sqkm", scenario_id=sid, network_mode="walking"
    )
    cycling = project_backend.serving.list_indicator_compare(
        indicator_slug="pop_per_sqkm", scenario_id=sid, network_mode="cycling"
    )

    assert len(walking) == 1
    assert walking[0].baseline_value_numeric == 10.0
    assert walking[0].scenario_value_numeric == 15.0
    assert walking[0].delta_numeric == 5.0
    assert len(cycling) == 1
    assert cycling[0].baseline_value_numeric == 100.0
    assert cycling[0].scenario_value_numeric == 140.0
    assert cycling[0].delta_numeric == 40.0


# silence unused-import warnings for IDs used only in synthesized rows
_ = (IndicatorResultSetId,)


# ---- F13: serving dedup to the most-recent succeeded result_set ----------


@pytest.mark.contract
def test_serving_results_dedup_to_latest_succeeded_set(
    project_backend: Any,
) -> None:
    """A re-apply creates a SECOND succeeded result_set for the same
    (indicator_slug, scenario_id). The serving read must return at most one
    row per feature_id — the most-recent set's value — not duplicates from
    every succeeded set (migration 0009 + memory parity)."""
    from datetime import timedelta

    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    t1 = datetime.now(UTC)
    t2 = t1 + timedelta(minutes=1)

    # First succeeded result_set: value 1.0, completed at t1.
    rs1 = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp_v1",
        code_version="test",
    )
    project_backend.indicator_result.write_indicator_results(
        rs1.id,
        [
            IndicatorResultRow(
                result_set_id=rs1.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=1.0,
                computed_at=t1,
            )
        ],
    )
    project_backend.indicator_result.complete_result_set(
        rs1.id, status="succeeded", completed_at=t1
    )

    # Re-apply: second succeeded result_set (distinct fingerprint), same
    # feature, value 2.0, completed later at t2.
    rs2 = project_backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp_v2",
        code_version="test",
    )
    project_backend.indicator_result.write_indicator_results(
        rs2.id,
        [
            IndicatorResultRow(
                result_set_id=rs2.id,
                feature_id=feat_id,
                value_type="numeric",
                value_numeric=2.0,
                computed_at=t2,
            )
        ],
    )
    project_backend.indicator_result.complete_result_set(
        rs2.id, status="succeeded", completed_at=t2
    )
    _publish(project_backend, rs2, mode="walking")

    rows = project_backend.serving.list_current_indicator_results(
        indicator_slug="pop_per_sqkm", network_mode="walking"
    )
    # Exactly one row (no duplicate feature_id), and the newer value wins.
    assert len(rows) == 1
    assert rows[0].feature_id == feat_id
    assert rows[0].value_numeric == 2.0
    assert rows[0].result_set_id == rs2.id


@pytest.mark.contract
def test_delete_all_indicator_results(project_backend: Any) -> None:
    """``delete_all`` removes every result set + its rows, returns the set count,
    and leaves features intact. Parity across both adapters."""
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    repo = project_backend.indicator_result
    for fp in ("fpA", "fpB"):
        rs = repo.open_result_set(
            indicator_slug="pop_per_sqkm",
            task_run_id=TaskId(uuid4()),
            scenario_id=None,
            config_snapshot_id=ConfigSnapshotId(uuid4()),
            parameters_hash="h",
            parameters_json={},
            input_fingerprint=fp,
            code_version="test",
        )
        repo.write_indicator_results(
            rs.id,
            [
                IndicatorResultRow(
                    result_set_id=rs.id,
                    feature_id=feat_id,
                    value_type="numeric",
                    value_numeric=1.0,
                    computed_at=datetime.now(UTC),
                )
            ],
        )
        repo.complete_result_set(
            rs.id, status="succeeded", completed_at=datetime.now(UTC)
        )

    deleted = repo.delete_all()
    assert deleted == 2
    # No current results remain, but the feature survives.
    assert (
        repo.find_current_succeeded_result_set(
            indicator_slug="pop_per_sqkm", scenario_id=None, network_mode=None
        )
        is None
    )
    assert (
        project_backend.serving.list_current_indicator_results(
            indicator_slug="pop_per_sqkm", network_mode="walking"
        )
        == []
    )
    assert len(project_backend.feature.list_current_features()) == 1
    # Idempotent: a second call is a no-op.
    assert repo.delete_all() == 0


@pytest.mark.contract
def test_current_succeeded_sets_by_slug(project_backend: Any) -> None:
    """The batch read-model behind GET /indicators: current succeeded set per
    slug, keyed by slug, filtered by network_mode, excluding non-succeeded.
    Parity across both adapters (one query in duckdb)."""
    from datetime import UTC, datetime

    _seed_indicator(project_backend)
    repo = project_backend.indicator_result

    walk = _open_set(project_backend, mode="walking", fp="a")
    repo.complete_result_set(
        walk.id, status="succeeded", completed_at=datetime.now(UTC)
    )
    _publish(project_backend, walk, mode="walking")
    # A cycling set left RUNNING — must NOT count as computed for cycling.
    _open_set(project_backend, mode="cycling", fp="b")

    walking = repo.current_succeeded_sets_by_slug(network_mode="walking")
    assert set(walking) == {"pop_per_sqkm"}
    assert walking["pop_per_sqkm"].id == walk.id

    # Cycling has only a running set → no current succeeded.
    assert repo.current_succeeded_sets_by_slug(network_mode="cycling") == {}
    # A mode with nothing at all → empty.
    assert repo.current_succeeded_sets_by_slug(network_mode="driving") == {}


# ---- retention (prune_result_history) ------------------------------


def _completed_set(
    backend: Any, *, slug: str, fp: str, rows_for: list[Any], mode: str = "walking"
) -> Any:
    rs = backend.indicator_result.open_result_set(
        indicator_slug=slug,
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode=mode,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint=fp,
        code_version="test",
    )
    return backend.indicator_result.write_results_and_complete(
        rs.id,
        [
            IndicatorResultRow(
                result_set_id=rs.id,
                feature_id=feature_id,
                value_type="numeric",
                value_numeric=1.0,
                computed_at=datetime.now(UTC),
            )
            for feature_id in rows_for
        ],
        completed_at=datetime.now(UTC),
    )


@pytest.mark.contract
def test_prune_result_history_keeps_serving_and_purges_the_rest(
    project_backend: Any,
) -> None:
    """Retention contract: after the prune, exactly the published members, the
    newest succeeded set per key, and running sets survive; historical
    compute-intermediate rows are gone and their sets are stamped
    rowless-by-design. Idempotent — a second run reports zeros."""
    from ghsci.storage.interfaces.indicator_result import (
        EPHEMERAL_GRAIN_LINEAGE_KEY,
    )

    project_backend.indicator_catalog.sync(
        _manifest(
            defs=[_def("pop_per_sqkm"), _def("dist_fresh_food")],
            h=f"h-{uuid4().hex[:6]}",
        )
    )
    feat_id, _, _, _ = _seed_feature(project_backend)
    repo = project_backend.indicator_result

    old_portal = _completed_set(
        project_backend, slug="pop_per_sqkm", fp="fp-old", rows_for=[feat_id]
    )
    new_portal = _completed_set(
        project_backend, slug="pop_per_sqkm", fp="fp-new", rows_for=[feat_id]
    )
    old_eph = _completed_set(
        project_backend, slug="dist_fresh_food", fp="fp-e-old", rows_for=[feat_id]
    )
    new_eph = _completed_set(
        project_backend, slug="dist_fresh_food", fp="fp-e-new", rows_for=[feat_id]
    )
    _publish(project_backend, new_portal, new_eph, mode="walking")

    ephemeral = {"dist_fresh_food": "sample_point"}
    preview = repo.prune_result_history(
        ephemeral_slugs_to_grain=ephemeral, dry_run=True
    )
    assert preview.dry_run is True
    assert preview.superseded_sets_deleted == 2  # old_portal + old_eph
    assert preview.superseded_rows_deleted == 2
    assert preview.ephemeral_rows_deleted == 1  # new_eph's surviving row
    assert preview.ephemeral_sets_stamped == 1
    # The dry run mutated nothing.
    assert len(repo.list_results(old_portal.id)) == 1

    report = repo.prune_result_history(ephemeral_slugs_to_grain=ephemeral)
    assert (
        report.superseded_sets_deleted,
        report.superseded_rows_deleted,
        report.ephemeral_rows_deleted,
        report.ephemeral_sets_stamped,
    ) == (2, 2, 1, 1)

    # Survivors: exactly the published pair; the portal row is intact, the
    # intermediate is rowless and stamped with its grain.
    assert repo.get_result_set(new_portal.id).status == "succeeded"
    stamped = repo.get_result_set(new_eph.id)
    assert stamped.lineage_json[EPHEMERAL_GRAIN_LINEAGE_KEY] == "sample_point"
    assert len(repo.list_results(new_portal.id)) == 1
    assert repo.list_results(new_eph.id) == []
    with pytest.raises(NotFoundError):
        repo.get_result_set(old_portal.id)
    with pytest.raises(NotFoundError):
        repo.get_result_set(old_eph.id)
    # Serving still answers with the published set.
    current = repo.find_current_succeeded_result_set(
        indicator_slug="pop_per_sqkm", scenario_id=None, network_mode="walking"
    )
    assert current is not None and current.id == new_portal.id

    again = repo.prune_result_history(ephemeral_slugs_to_grain=ephemeral)
    assert (
        again.superseded_sets_deleted,
        again.superseded_rows_deleted,
        again.ephemeral_rows_deleted,
        again.ephemeral_sets_stamped,
        again.orphan_generations_deleted,
    ) == (0, 0, 0, 0, 0)


@pytest.mark.contract
def test_prune_result_history_keeps_unpublished_newest_and_running(
    project_backend: Any,
) -> None:
    """The planner's private-build read (newest succeeded, even unpublished)
    and in-flight sets survive; a superseded published generation's manifest
    rows are removed once its publication pointer moves on."""
    _seed_indicator(project_backend)
    feat_id, _, _, _ = _seed_feature(project_backend)
    repo = project_backend.indicator_result

    first = _completed_set(
        project_backend, slug="pop_per_sqkm", fp="g1", rows_for=[feat_id]
    )
    _publish(project_backend, first, mode="walking")
    second = _completed_set(
        project_backend, slug="pop_per_sqkm", fp="g2", rows_for=[feat_id]
    )
    _publish(project_backend, second, mode="walking")  # supersedes first's gen
    unpublished = _completed_set(
        project_backend, slug="pop_per_sqkm", fp="g3", rows_for=[feat_id]
    )
    running = repo.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_run_id=TaskId(uuid4()),
        scenario_id=None,
        network_mode="walking",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="g4",
        code_version="test",
    )

    report = repo.prune_result_history(ephemeral_slugs_to_grain={})
    # 'first' is neither published (its generation was superseded) nor newest.
    assert report.superseded_sets_deleted == 1
    assert report.orphan_generations_deleted == 1
    assert repo.get_result_set(second.id).status == "succeeded"
    assert repo.get_result_set(unpublished.id).status == "succeeded"
    assert repo.get_result_set(running.id).status == "running"
