"""Scenario map reads obey the same spatial and observation contracts."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import shapely

from ghsci.spatial.geo import reproject
from ghsci.storage.ids import ConfigSnapshotId, FeatureId, ScenarioDeltaId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from ghsci.storage.interfaces.scenario import ScenarioDelta
from tests.contract.test_layer_transport_contract import (
    _feature_write_at,
    _register_type,
    _seed_types_only,
    project_backend,
)

__all__ = ["project_backend"]


def _scenario(b: Any, parent: Any = None) -> Any:
    return b.scenario.create_scenario(
        project_id=b.project_id,
        name=f"map scenario {uuid4()}",
        parent_scenario_id=parent,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )


@pytest.mark.parametrize("limit", [0, 1, None])
def test_scenario_filters_before_limit(project_backend: Any, limit: int | None) -> None:
    b = project_backend
    ft, src, run = _seed_types_only(b)
    b.feature.bulk_insert_features(
        [
            _feature_write_at(
                ftype_id=ft, src_id=src, run_id=run, record_ref=str(x), x0=x
            )
            for x in (0.0, 10.0)
        ]
    )
    args = dict(feature_type_slug="grid_cell", bbox=(10.2, 0.2, 10.8, 0.8), limit=limit)
    baseline = b.feature.list_current_features_geojson(**args)
    scenario = b.feature.list_current_features_geojson(**args, scenario_id=_scenario(b))
    assert scenario == baseline
    assert len(scenario) == (0 if limit == 0 else 1)


def test_scenario_projected_geojson(project_backend: Any) -> None:
    b = project_backend
    _, src, run = _seed_types_only(b)
    network = _register_type(b, slug="network")
    point = _register_type(b, slug="sample_point")
    wgs84 = shapely.Point(-15.4, 28)
    projected = reproject(wgs84, src_crs="EPSG:4326", dst_crs="EPSG:32628")
    for ft, slug, geom, attrs in (
        (network, "network", wgs84, {"target_crs": "EPSG:32628"}),
        (point, "sample_point", projected, {}),
    ):
        b.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=ft,
                    type_slug=slug,
                    source_id=src,
                    ingestion_run_id=run,
                    geometry_wkb_hex=shapely.to_wkb(geom, hex=True),
                    source_record_ref=slug,
                    attributes_json=attrs,
                    valid_from=datetime.now(UTC),
                )
            ]
        )
    sid = _scenario(b)
    args = dict(
        feature_type_slug="sample_point", bbox=(-15.5, 27.9, -15.3, 28.1), limit=1
    )
    baseline = b.feature.list_current_features_geojson(**args)
    scenario = b.feature.list_current_features_geojson(**args, scenario_id=sid)
    assert len(scenario) == len(baseline) == 1
    assert scenario[0].geometry["coordinates"] == pytest.approx([-15.4, 28])
    assert not b.feature.list_current_features_geojson(
        feature_type_slug="sample_point", scenario_id=sid, bbox=(0, 0, 1, 1)
    )


@pytest.mark.parametrize(
    "kind,payload,expected",
    [
        (
            "observation_override",
            {"value_type": "numeric", "value_numeric": 200.0},
            200.0,
        ),
        ("observation_remove", {}, None),
        (
            "observation_override",
            {"value_type": "numeric", "quality_flag": "null"},
            None,
        ),
    ],
)
def test_geojson_effective_observations(
    project_backend: Any, kind: Any, payload: dict[str, Any], expected: float | None
) -> None:
    b = project_backend
    ft, src, run = _seed_types_only(b)
    cells = b.feature.bulk_insert_features(
        [
            _feature_write_at(
                ftype_id=ft, src_id=src, run_id=run, record_ref=str(x), x0=x
            )
            for x in (0.0, 10.0)
        ]
    )
    b.observation.bulk_upsert_current_observations(
        [
            ObservationWrite(
                feature_id=c.id,
                source_id=src,
                ingestion_run_id=run,
                attribute_key="population_total",
                value_type="numeric",
                value_numeric=100.0,
                valid_from=datetime.now(UTC),
            )
            for c in cells
        ]
    )
    parent = _scenario(b)
    b.scenario.add_delta(
        parent,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=parent,
            delta_kind=kind,
            target_feature_id=cells[0].id,
            target_attribute_key="population_total",
            payload_json=payload,
            created_at=datetime.now(UTC),
        ),
    )
    rows = b.feature.list_current_features_geojson(
        feature_type_slug="grid_cell",
        scenario_id=_scenario(b, parent),
        include_observations=["population_total"],
    )
    assert rows[0].properties.get("population_total") == expected
    assert rows[1].properties["population_total"] == 100.0


@pytest.mark.parametrize("scenario", [False, True])
def test_observation_enrichment_is_page_scoped(
    project_backend: Any,
    monkeypatch: Any,
    scenario: bool,
) -> None:
    b = project_backend
    ft, src, run = _seed_types_only(b)
    cells = b.feature.bulk_insert_features(
        [
            _feature_write_at(
                ftype_id=ft, src_id=src, run_id=run, record_ref=str(x), x0=x
            )
            for x in (0.0, 10.0)
        ]
    )
    repo_type = type(b.observation)
    original = repo_type.list_current_observations
    calls = []

    def checked(self: Any, **kwargs: Any) -> Any:
        calls.append(set(kwargs["feature_ids"]))
        return original(self, **kwargs)

    monkeypatch.setattr(repo_type, "list_current_observations", checked)
    rows = b.feature.list_current_features_geojson(
        feature_type_slug="grid_cell",
        bbox=(10.2, 0.2, 10.8, 0.8),
        limit=1,
        scenario_id=_scenario(b) if scenario else None,
        include_observations=["population_total", "population_total"],
    )
    assert [r.id for r in rows] == [cells[1].id]
    assert calls == [{cells[1].id}]
    assert not b.observation.list_current_observations(
        feature_type_slug="grid_cell",
        feature_ids=[],
    )


def test_scenario_added_feature_receives_its_observation(project_backend: Any) -> None:
    b = project_backend
    ft, src, run = _seed_types_only(b)
    sid = _scenario(b)
    fid = FeatureId(uuid4())
    b.scenario.add_deltas(
        sid,
        [
            ScenarioDelta(
                id=ScenarioDeltaId(uuid4()),
                scenario_id=sid,
                delta_kind="feature_add",
                target_feature_type_slug="grid_cell",
                payload_json={
                    "id": str(fid),
                    "feature_type_id": str(ft),
                    "source_id": str(src),
                    "ingestion_run_id": str(run),
                    "source_record_ref": "added",
                    "geometry_wkb_hex": shapely.to_wkb(
                        shapely.box(10, 0, 11, 1), hex=True
                    ),
                },
                created_at=datetime.now(UTC),
            ),
            ScenarioDelta(
                id=ScenarioDeltaId(uuid4()),
                scenario_id=sid,
                delta_kind="observation_override",
                target_feature_id=fid,
                target_attribute_key="population_total",
                payload_json={
                    "source_id": str(src),
                    "ingestion_run_id": str(run),
                    "value_type": "numeric",
                    "value_numeric": 42.0,
                },
                created_at=datetime.now(UTC),
            ),
        ],
    )
    rows = b.feature.list_current_features_geojson(
        feature_type_slug="grid_cell",
        scenario_id=sid,
        bbox=(10.2, 0.2, 10.8, 0.8),
        limit=1,
        include_observations=["population_total"],
    )
    assert len(rows) == 1 and rows[0].id == fid
    assert rows[0].properties["population_total"] == 42


def test_scenario_does_not_materialize_postgres_baseline(
    project_backend: Any, backend_kind: str, monkeypatch: Any
) -> None:
    if backend_kind != "postgres":
        pytest.skip("PostgreSQL-native viewport pushdown")
    b = project_backend
    ft, src, run = _seed_types_only(b)
    cells = b.feature.bulk_insert_features(
        [
            _feature_write_at(
                ftype_id=ft, src_id=src, run_id=run, record_ref=str(x), x0=x
            )
            for x in (0.0, 10.0)
        ]
    )
    sid = _scenario(b)
    b.scenario.add_delta(
        sid,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=sid,
            delta_kind="feature_remove",
            target_feature_id=cells[0].id,
            created_at=datetime.now(UTC),
        ),
    )

    def forbidden(**kwargs: Any) -> Any:
        pytest.fail("scenario viewport loaded the entire baseline")

    monkeypatch.setattr(b.feature, "list_current_features", forbidden)
    rows = b.feature.list_current_features_geojson(
        feature_type_slug="grid_cell", scenario_id=sid, limit=1
    )
    assert [r.id for r in rows] == [cells[1].id]


def test_scenario_retains_fractional_coordinate_precision(project_backend: Any) -> None:
    b = project_backend
    ft, src, run = _seed_types_only(b)
    write = _feature_write_at(
        ftype_id=ft, src_id=src, run_id=run, record_ref="fractional", x0=0
    )
    b.feature.bulk_insert_features(
        [
            write.model_copy(
                update={
                    "geometry_wkb_hex": shapely.to_wkb(
                        shapely.box(0, 0, 1 / 70, 1 / 70), hex=True
                    ),
                }
            )
        ]
    )
    sid = _scenario(b)
    from ghsci.storage._geojson import scenario_geojson

    expected = scenario_geojson(
        b.feature.list_current_features(
            feature_type_slug="grid_cell",
            scenario_id=sid,
        ),
        src_crs="EPSG:4326",
        bbox=None,
        limit=1,
    )
    assert (
        b.feature.list_current_features_geojson(
            feature_type_slug="grid_cell",
            scenario_id=sid,
            limit=1,
        )
        == expected
    )
