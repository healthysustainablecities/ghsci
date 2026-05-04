"""Tier 3 — Scenario overlay reads on FeatureRelationship (slice 6c).

Per ``docs/architecture/14_SCENARIO_ARCHITECTURE.md``:

* ``relationship_add`` deltas surface new edges in scenario reads.
* ``relationship_remove`` deltas filter baseline edges out of scenario
  reads.
* Closure (``list_descendants_of`` / ``list_ancestors_of``) is computed
  over the **effective** edge set under the scenario chain, not the
  baseline closure table.
* Multi-level chain: leaf supersedes ancestors.
* Cycle prevention applies to scenario adds too — adding an edge that
  would close a containment cycle in the effective graph raises.

Parametrized over ``[memory, duckdb]``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import CycleDetectedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
    ScenarioDeltaId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipWrite,
)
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


def _seed_features(
    backend: Any, n: int = 4
) -> tuple[list[FeatureId], FeatureTypeId, DataSourceId, IngestionRunId]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="urban_region",
        provider="custom",
        storage_type="vector",
        integration_role="urban_region",
        loader="custom_loader",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    run = IngestionRunId(uuid4())
    rows = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype.id,
                type_slug="region",
                source_id=source.id,
                ingestion_run_id=run,
                geometry_wkb_hex=_POLY_WKB_HEX,
                source_record_ref=f"r{i}",
                valid_from=datetime.now(UTC),
            )
            for i in range(n)
        ]
    )
    return [r.id for r in rows], ftype.id, source.id, run


def _containment(parent: FeatureId, child: FeatureId, run: IngestionRunId) -> Any:
    return RelationshipWrite(
        parent_feature_id=parent,
        child_feature_id=child,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=run,
        valid_from=datetime.now(UTC),
    )


def _scenario(backend: Any, *, parent: ScenarioId | None = None) -> ScenarioId:
    return backend.scenario.create_scenario(
        project_id=ProjectId(uuid4()),
        name=f"scn-{uuid4().hex[:6]}",
        parent_scenario_id=parent,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )


def _add_rel(
    backend: Any,
    sid: ScenarioId,
    *,
    parent: FeatureId,
    child: FeatureId,
    kind: RelationshipKind = "spatial_containment",
    metric: str | None = None,
    distance_m: float | None = None,
    remove: bool = False,
) -> None:
    backend.scenario.add_delta(
        sid,
        ScenarioDelta(
            id=ScenarioDeltaId(uuid4()),
            scenario_id=sid,
            delta_kind="relationship_remove" if remove else "relationship_add",
            payload_json={
                "parent_feature_id": str(parent),
                "child_feature_id": str(child),
                "relationship_kind": kind,
                "relationship_metric": metric,
                "distance_m": distance_m,
            },
            created_at=datetime.now(UTC),
        ),
    )


# ---- Direct reads ---------------------------------------------------


@pytest.mark.contract
def test_baseline_passthrough_with_empty_scenario(project_backend: Any) -> None:
    [a, b, _, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    rel = project_backend.feature_relationship
    children = rel.list_children_of(
        a, relationship_kind="spatial_containment", scenario_id=sid
    )
    assert {r.child_feature_id for r in children} == {b}


@pytest.mark.contract
def test_relationship_add_appears_in_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=a, child=c)

    rel = project_backend.feature_relationship
    children = rel.list_children_of(
        a, relationship_kind="spatial_containment", scenario_id=sid
    )
    assert {r.child_feature_id for r in children} == {b, c}

    # Baseline unchanged.
    base_children = rel.list_children_of(a, relationship_kind="spatial_containment")
    assert {r.child_feature_id for r in base_children} == {b}


@pytest.mark.contract
def test_relationship_remove_filters_in_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run), _containment(a, c, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=a, child=b, remove=True)

    rel = project_backend.feature_relationship
    children = rel.list_children_of(
        a, relationship_kind="spatial_containment", scenario_id=sid
    )
    assert {r.child_feature_id for r in children} == {c}


@pytest.mark.contract
def test_parent_of_under_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    # In scenario, b is moved from under a to under c.
    _add_rel(project_backend, sid, parent=a, child=b, remove=True)
    _add_rel(project_backend, sid, parent=c, child=b)

    rel = project_backend.feature_relationship
    parent = rel.list_parent_of(
        b, relationship_kind="spatial_containment", scenario_id=sid
    )
    assert parent is not None
    assert parent.parent_feature_id == c
    # Baseline unaffected.
    base_parent = rel.list_parent_of(b, relationship_kind="spatial_containment")
    assert base_parent is not None
    assert base_parent.parent_feature_id == a


# ---- Transitive (closure under scenario) ----------------------------


@pytest.mark.contract
def test_descendants_of_includes_scenario_adds(project_backend: Any) -> None:
    [a, b, c, d], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run), _containment(b, c, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=c, child=d)

    rel = project_backend.feature_relationship
    desc = rel.list_descendants_of(
        a, relationship_kind="spatial_containment", scenario_id=sid
    )
    assert {r.child_feature_id for r in desc} == {b, c, d}

    # Baseline unaffected.
    base_desc = rel.list_descendants_of(a, relationship_kind="spatial_containment")
    assert {r.child_feature_id for r in base_desc} == {b, c}


@pytest.mark.contract
def test_descendants_of_excludes_scenario_removes(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run), _containment(b, c, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=b, child=c, remove=True)

    rel = project_backend.feature_relationship
    desc = rel.list_descendants_of(
        a, relationship_kind="spatial_containment", scenario_id=sid
    )
    assert {r.child_feature_id for r in desc} == {b}


@pytest.mark.contract
def test_ancestors_of_under_scenario(project_backend: Any) -> None:
    [a, b, c, d], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run), _containment(b, c, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=c, child=d)

    rel = project_backend.feature_relationship
    anc = rel.list_ancestors_of(
        d, relationship_kind="spatial_containment", scenario_id=sid
    )
    assert {r.parent_feature_id for r in anc} == {a, b, c}


@pytest.mark.contract
def test_descendants_max_depth_under_scenario(project_backend: Any) -> None:
    [a, b, c, d], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run), _containment(b, c, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=c, child=d)

    rel = project_backend.feature_relationship
    desc = rel.list_descendants_of(
        a, relationship_kind="spatial_containment", scenario_id=sid, max_depth=2
    )
    assert {r.child_feature_id for r in desc} == {b, c}


@pytest.mark.contract
def test_chain_leaf_supersedes_relationship(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )

    project_id = ProjectId(uuid4())
    parent = project_backend.scenario.create_scenario(
        project_id=project_id,
        name="parent",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    _add_rel(project_backend, parent, parent=a, child=c)

    leaf = project_backend.scenario.create_scenario(
        project_id=project_id,
        name="leaf",
        parent_scenario_id=parent,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    _add_rel(project_backend, leaf, parent=a, child=c, remove=True)

    rel = project_backend.feature_relationship
    children = rel.list_children_of(
        a, relationship_kind="spatial_containment", scenario_id=leaf
    )
    assert {r.child_feature_id for r in children} == {b}
    parent_children = rel.list_children_of(
        a, relationship_kind="spatial_containment", scenario_id=parent
    )
    assert {r.child_feature_id for r in parent_children} == {b, c}


# ---- Proximity overlay ----------------------------------------------


@pytest.mark.contract
def test_list_proximate_under_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=a,
                child_feature_id=b,
                relationship_kind="network_proximity",
                relationship_metric="network_walking",
                distance_m=300.0,
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
        ]
    )
    sid = _scenario(project_backend)
    _add_rel(
        project_backend,
        sid,
        parent=a,
        child=c,
        kind="network_proximity",
        metric="network_walking",
        distance_m=200.0,
    )

    rel = project_backend.feature_relationship
    prox = rel.list_proximate(
        source_feature_id=a,
        relationship_kind="network_proximity",
        relationship_metric="network_walking",
        max_distance_m=400.0,
        scenario_id=sid,
    )
    assert {r.child_feature_id for r in prox} == {b, c}


# ---- Cycle prevention in scenario adds ------------------------------


@pytest.mark.contract
def test_scenario_add_cannot_close_cycle(project_backend: Any) -> None:
    [a, b, _, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    # Adding (b, a) under the scenario would close a cycle in the
    # effective graph.
    _add_rel(project_backend, sid, parent=b, child=a)

    # Reading descendants of `a` under the cycle-forming scenario
    # raises rather than looping.
    rel = project_backend.feature_relationship
    with pytest.raises(CycleDetectedError):
        rel.list_descendants_of(
            a, relationship_kind="spatial_containment", scenario_id=sid
        )


@pytest.mark.contract
def test_downstream_cycle_detected(project_backend: Any) -> None:
    """Cycle entirely below the source: A→B baseline; scenario adds
    B→C and C→B. BFS from A must detect the B↔C cycle even though
    neither node is the source."""
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=b, child=c)
    _add_rel(project_backend, sid, parent=c, child=b)

    rel = project_backend.feature_relationship
    with pytest.raises(CycleDetectedError):
        rel.list_descendants_of(
            a, relationship_kind="spatial_containment", scenario_id=sid
        )


# ---- list_relationships_by_kind --------------------------------------


@pytest.mark.contract
def test_list_relationships_by_kind_under_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=a, child=c)

    rel = project_backend.feature_relationship
    rows = rel.list_relationships_by_kind(
        relationship_kind="spatial_containment",
        child_type_slug="region",
        scenario_id=sid,
    )
    assert {(r.parent_feature_id, r.child_feature_id) for r in rows} == {
        (a, b),
        (a, c),
    }
