"""Tier 3 — Scenario overlay reads on Feature + Observation.

Per ``docs/architecture/14_SCENARIO_ARCHITECTURE.md``:

* ``feature_add`` deltas surface synthesized features in scenario reads.
* ``feature_remove`` filters baseline features out of scenario reads.
* ``observation_override`` supersedes baseline observations.
* ``observation_remove`` filters baseline observations.

Multi-level chain: leaf scenario supersedes ancestors.

Parametrized over ``[memory, duckdb]``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import NotFoundError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
    ScenarioDeltaId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.storage.interfaces.scenario import ScenarioDelta

_POLY_WKB_HEX = (
    "0103000000010000000500000000000000000000000000000000000000"
    "000000000000F03F00000000000000000000000000000000000000000000F03F"
    "000000000000F03F0000000000000000000000000000F03F0000000000000000"
)


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(ProjectId(uuid4()))
    else:
        from ghsci.settings import DeploymentConfig
        from ghsci.storage.duckdb import DuckdbBackend

        deployment = DeploymentConfig.model_validate(
            {
                "storage": {
                    "data_dir": str(tmp_path),
                    "global_db_path": str(tmp_path / "global.duckdb"),
                    "project_db_dir": str(tmp_path / "projects"),
                }
            }
        )
        backend = DuckdbBackend(deployment)
        try:
            yield backend.open_project_backend(ProjectId(uuid4()))
        finally:
            backend.close()


def _seed(backend: Any) -> tuple[FeatureTypeId, DataSourceId, IngestionRunId]:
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
            "title": "GHS-POP",
            "attribution": "© JRC",
            "license": "CC-BY-4.0",
            "citations": ["x"],
        },
    )
    return ftype.id, source.id, IngestionRunId(uuid4())


def _feat(
    ftype: FeatureTypeId,
    src: DataSourceId,
    run: IngestionRunId,
    *,
    record_ref: str = "cell_1",
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype,
        type_slug="grid_cell",
        source_id=src,
        ingestion_run_id=run,
        geometry_wkb_hex=_POLY_WKB_HEX,
        source_record_ref=record_ref,
        valid_from=datetime.now(UTC),
    )


def _obs(
    feature_id: FeatureId,
    src: DataSourceId,
    run: IngestionRunId,
    *,
    attr: str = "population_total",
    value: float = 100.0,
) -> ObservationWrite:
    return ObservationWrite(
        feature_id=feature_id,
        source_id=src,
        ingestion_run_id=run,
        attribute_key=attr,
        value_type="numeric",
        value_numeric=value,
        valid_from=datetime.now(UTC),
    )


# ---- Feature overlay -----------------------------------------------


@pytest.mark.contract
def test_feature_add_appears_in_scenario(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    [base] = project_backend.feature.bulk_insert_features(
        [_feat(ftype, src, run, record_ref="b")]
    )
    sid = project_backend.scenario.create_scenario(
        project_id=ProjectId(uuid4()),
        name="add",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    new_id = FeatureId(uuid4())
    project_backend.scenario.add_delta(
        sid,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=sid,
            delta_kind="feature_add",
            target_feature_type_slug="grid_cell",
            payload_json={
                "id": str(new_id),
                "feature_type_id": str(ftype),
                "type_slug": "grid_cell",
                "source_id": str(src),
                "ingestion_run_id": str(run),
                "geometry_wkb_hex": _POLY_WKB_HEX,
                "source_record_ref": "scn-add-1",
            },
            created_at=datetime.now(UTC),
        ),
    )

    listed = project_backend.feature.list_current_features(scenario_id=sid)
    assert {r.id for r in listed} == {base.id, new_id}

    listed_baseline = project_backend.feature.list_current_features()
    assert {r.id for r in listed_baseline} == {base.id}


@pytest.mark.contract
def test_feature_remove_filters_in_scenario(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    [base] = project_backend.feature.bulk_insert_features([_feat(ftype, src, run)])
    sid = project_backend.scenario.create_scenario(
        project_id=ProjectId(uuid4()),
        name="rm",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    project_backend.scenario.add_delta(
        sid,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=sid,
            delta_kind="feature_remove",
            target_feature_id=base.id,
            created_at=datetime.now(UTC),
        ),
    )
    assert project_backend.feature.list_current_features(scenario_id=sid) == []
    with pytest.raises(NotFoundError):
        project_backend.feature.get(base.id, scenario_id=sid)
    # Baseline still present.
    assert project_backend.feature.get(base.id).id == base.id


@pytest.mark.contract
def test_observation_override_supersedes(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features([_feat(ftype, src, run)])
    [base_obs] = project_backend.observation.bulk_upsert_current_observations(
        [_obs(feat.id, src, run, value=10.0)]
    )
    sid = project_backend.scenario.create_scenario(
        project_id=ProjectId(uuid4()),
        name="ovr",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    project_backend.scenario.add_delta(
        sid,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=sid,
            delta_kind="observation_override",
            target_feature_id=feat.id,
            target_attribute_key="population_total",
            payload_json={"value_type": "numeric", "value_numeric": 999.0},
            created_at=datetime.now(UTC),
        ),
    )
    listed = project_backend.observation.list_for_feature(feat.id, scenario_id=sid)
    assert len(listed) == 1
    assert listed[0].value_numeric == 999.0
    # Baseline read unchanged.
    [base_check] = project_backend.observation.list_for_feature(feat.id)
    assert base_check.id == base_obs.id
    assert base_check.value_numeric == 10.0


@pytest.mark.contract
def test_observation_remove_filters_in_scenario(project_backend: Any) -> None:
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features([_feat(ftype, src, run)])
    project_backend.observation.bulk_upsert_current_observations(
        [_obs(feat.id, src, run)]
    )
    sid = project_backend.scenario.create_scenario(
        project_id=ProjectId(uuid4()),
        name="orm",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    project_backend.scenario.add_delta(
        sid,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=sid,
            delta_kind="observation_remove",
            target_feature_id=feat.id,
            target_attribute_key="population_total",
            created_at=datetime.now(UTC),
        ),
    )
    assert project_backend.observation.list_for_feature(feat.id, scenario_id=sid) == []
    # Baseline still present.
    assert project_backend.observation.list_for_feature(feat.id) != []


@pytest.mark.contract
def test_chain_leaf_supersedes_ancestor(project_backend: Any) -> None:
    """Two-level chain: ancestor sets a value; leaf overrides it again.
    The scenario read returns the leaf's value."""
    ftype, src, run = _seed(project_backend)
    [feat] = project_backend.feature.bulk_insert_features([_feat(ftype, src, run)])
    project_backend.observation.bulk_upsert_current_observations(
        [_obs(feat.id, src, run, value=10.0)]
    )
    project_id = ProjectId(uuid4())

    parent = project_backend.scenario.create_scenario(
        project_id=project_id,
        name="parent",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    project_backend.scenario.add_delta(
        parent,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=parent,
            delta_kind="observation_override",
            target_feature_id=feat.id,
            target_attribute_key="population_total",
            payload_json={"value_type": "numeric", "value_numeric": 50.0},
            created_at=datetime.now(UTC),
        ),
    )
    leaf = project_backend.scenario.create_scenario(
        project_id=project_id,
        name="leaf",
        parent_scenario_id=parent,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    project_backend.scenario.add_delta(
        leaf,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=leaf,
            delta_kind="observation_override",
            target_feature_id=feat.id,
            target_attribute_key="population_total",
            payload_json={"value_type": "numeric", "value_numeric": 200.0},
            created_at=datetime.now(UTC),
        ),
    )

    [obs] = project_backend.observation.list_for_feature(feat.id, scenario_id=leaf)
    assert obs.value_numeric == 200.0
    [parent_obs] = project_backend.observation.list_for_feature(
        feat.id, scenario_id=parent
    )
    assert parent_obs.value_numeric == 50.0
