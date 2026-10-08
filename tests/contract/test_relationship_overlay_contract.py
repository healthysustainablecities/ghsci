"""Tier 3 — Scenario overlay reads on FeatureRelationship (slice 6c).

Per ``docs/architecture/14_SCENARIO_ARCHITECTURE.md``:

* ``relationship_add`` deltas surface new edges in scenario reads.
* ``relationship_remove`` deltas filter baseline edges out of scenario
  reads.
* Multi-level chain: leaf supersedes ancestors.

Parametrized over the registered storage backends.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ScenarioDeltaId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioDelta
from tests._support.backends import ingestion_run, open_backend, open_project

_POLY_WKB_HEX = "0103000000010000000500000000000000000000000000000000000000000000000000F03F0000000000000000000000000000F03F000000000000F03F0000000000000000000000000000F03F00000000000000000000000000000000"


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _seed_features(
    backend: Any, n: int = 4
) -> tuple[list[FeatureId], FeatureTypeId, DataSourceId, IngestionRunId]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="region",
        name="Region",
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="region",
        provider="custom",
        storage_type="vector",
        integration_role="region",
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
    run = ingestion_run(backend)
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
        # The handle's own project: scenario.project_id is a foreign key under a
        # shared schema, so a scenario belongs to a project that exists.
        project_id=backend.contract_project_id,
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


def _edges(
    backend: Any,
    sid: ScenarioId | None = None,
    kind: RelationshipKind = "spatial_containment",
) -> set[tuple[FeatureId, FeatureId]]:
    """``(parent, child)`` of every effective edge of ``kind`` — under ``sid``,
    or the baseline when ``None``."""
    return {
        (r.parent_feature_id, r.child_feature_id)
        for r in backend.feature_relationship.list_relationships_by_kind(
            relationship_kind=kind, child_type_slug="", scenario_id=sid
        )
    }


# ---- Direct reads ---------------------------------------------------


@pytest.mark.contract
def test_baseline_passthrough_with_empty_scenario(project_backend: Any) -> None:
    [a, b, _, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    assert _edges(project_backend, sid) == {(a, b)}


@pytest.mark.contract
def test_relationship_add_appears_in_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=a, child=c)

    assert _edges(project_backend, sid) == {(a, b), (a, c)}

    # Baseline unchanged.
    assert _edges(project_backend) == {(a, b)}


@pytest.mark.contract
def test_relationship_remove_filters_in_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run), _containment(a, c, run)]
    )
    sid = _scenario(project_backend)
    _add_rel(project_backend, sid, parent=a, child=b, remove=True)

    assert _edges(project_backend, sid) == {(a, c)}


@pytest.mark.contract
def test_reparent_under_scenario(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )
    sid = _scenario(project_backend)
    # In scenario, b is moved from under a to under c.
    _add_rel(project_backend, sid, parent=a, child=b, remove=True)
    _add_rel(project_backend, sid, parent=c, child=b)

    assert _edges(project_backend, sid) == {(c, b)}
    # Baseline unaffected.
    assert _edges(project_backend) == {(a, b)}


@pytest.mark.contract
def test_chain_leaf_supersedes_relationship(project_backend: Any) -> None:
    [a, b, c, _], _, _, run = _seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [_containment(a, b, run)]
    )

    # Both scenarios belong to the handle's project — scenario.project_id is a
    # foreign key under a shared schema.
    project_id = project_backend.contract_project_id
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

    assert _edges(project_backend, leaf) == {(a, b)}
    assert _edges(project_backend, parent) == {(a, b), (a, c)}


# ---- Proximity overlay ----------------------------------------------


@pytest.mark.contract
def test_proximity_add_under_scenario(project_backend: Any) -> None:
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

    assert _edges(project_backend, sid, "network_proximity") == {(a, b), (a, c)}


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
