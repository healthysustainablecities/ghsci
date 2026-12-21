"""Scenario map reads obey the same spatial contract, and lay over a grid layer."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
import shapely

from ghsci.spatial.geo import reproject
from ghsci.storage.ids import ConfigSnapshotId, FeatureId, ScenarioDeltaId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.scenario import ScenarioDelta
from ghsci.storage.scenario_overlay import grid_values
from tests._support.feature_seed import register_type
from tests._support.grid import write_grid, write_layer
from tests.contract.test_layer_transport_contract import (
    _feature_write_at,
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
    network = register_type(b, slug="network")
    point = register_type(b, slug="sample_point")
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
def test_a_scenario_changes_the_values_of_a_grid_layer(
    project_backend: Any, kind: Any, payload: dict[str, Any], expected: float | None
) -> None:
    b = project_backend
    cells = write_grid(b, {"changed": (0, 0), "kept": (0, 1)})
    changed, kept = cells["changed"], cells["kept"]
    write_layer(b, "population_total", dict.fromkeys(cells.values(), 100.0))
    write_layer(b, "lst_c", dict.fromkeys(cells.values(), 30.0))
    parent = _scenario(b)
    added = FeatureId(uuid4())
    for target, delta_kind, what in (
        (changed, kind, payload),
        # a square the scenario adds has the people it gives it
        (added, "observation_override", {"value_type": "numeric", "value_numeric": 42}),
    ):
        b.scenario.add_delta(
            parent,
            ScenarioDelta(
                id=ScenarioDeltaId(uuid4()),
                scenario_id=parent,
                delta_kind=delta_kind,
                target_feature_id=target,
                target_attribute_key="population_total",
                payload_json=what,
                created_at=datetime.now(UTC),
            ),
        )
    sid = _scenario(b, parent)

    people = grid_values(b, "population_total", scenario_id=sid)
    assert people.get(changed) == expected
    assert (changed in people) == (expected is not None)
    assert (people[kept], people[added]) == (100.0, 42)
    # A null the scenario sets is a null; a value it removes is nothing.
    with_nulls = grid_values(b, "population_total", scenario_id=sid, include_nulls=True)
    assert (changed in with_nulls) == (kind == "observation_override")
    # It changes nothing else.
    assert grid_values(b, "lst_c", scenario_id=sid) == b.grid_layers.values("lst_c")
    assert b.grid_layers.values("population_total")[changed] == 100.0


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
