"""Tier 3 — FeatureRelationship transitive-read + write invariants.

Parametrized over the registered storage backends.

Invariants under test (per ``06_CANONICAL_DATA_MODEL.md``
``curated.feature_relationship``):

* ``spatial_containment`` (transitive): one parent per child; depth-N
  descendants are recomputed on read (no materialized closure table).
* ``network_proximity`` / ``euclidean_proximity`` (non-transitive):
  many-to-many; transitive reads return nothing.
* ``bulk_upsert_current_relationships`` is the only legal write path;
  retires-old + inserts-new, rejecting cycles by walking the base edges.
* Per-kind partial-unique invariant on the active set:
  - containment: one row per ``(child, kind, scenario_id)``.
  - proximity: one row per
    ``(parent, child, kind, metric, scenario_id)``.

This slice exercises baseline (``scenario_id=None``); scenario overlay reads
are covered in ``test_relationship_overlay_contract``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.errors import CycleDetectedError, PreconditionFailedError
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from tests._support.backends import ingestion_run, open_backend, open_project
from tests._support.relationship_fixtures import (
    POLY_WKB_HEX,
    containment,
    seed_features,
    seed_group,
)


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield open_project(b).backend


def _current_edges(
    backend: Any, kind: str = "spatial_containment"
) -> set[tuple[FeatureId, FeatureId]]:
    """``(parent, child)`` of every current baseline edge of ``kind`` with
    current endpoints."""
    return {
        (r.parent_feature_id, r.child_feature_id)
        for r in backend.feature_relationship.list_relationships_by_kind(
            relationship_kind=kind, child_type_slug=""
        )
    }


# ---- Containment writes + transitive reads ----


@pytest.mark.contract
def test_count_current_children_by_parent(project_backend: Any) -> None:
    """SQL count pushdown filters by both endpoint types and omits zero parents."""
    [region, empty_region], _, _, _ = seed_features(
        project_backend, count=2, type_slug="region"
    )
    [cell_a, cell_b, cell_c], _, _, cell_run = seed_features(
        project_backend, count=3, type_slug="grid_cell"
    )
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [
            containment(region, cell_a, run_id=cell_run),
            containment(region, cell_b, run_id=cell_run),
            containment(region, cell_c, run_id=cell_run),
        ]
    )

    counts = project_backend.feature_relationship.count_current_children_by_parent(
        relationship_kind="spatial_containment",
        child_type_slug="grid_cell",
        parent_type_slug="region",
    )
    assert counts == {region: 3}
    assert empty_region not in counts
    # the same edges, child to parent: what the count credits each child to
    parents = project_backend.feature_relationship.current_parent_by_child(
        relationship_kind="spatial_containment",
        child_type_slug="grid_cell",
        parent_type_slug="region",
    )
    assert parents == {cell_a: region, cell_b: region, cell_c: region}


@pytest.mark.contract
def test_direct_relationship_write_to_retired_feature_fails(
    project_backend: Any,
) -> None:
    [a, b], ftype, src, run = seed_features(project_backend, count=2)
    # A disjoint new-run batch retires the original features for this
    # feature_type/source group.
    run2 = ingestion_run(project_backend)
    project_backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype,
                type_slug="grid_cell",
                source_id=src,
                ingestion_run_id=run2,
                geometry_wkb_hex=POLY_WKB_HEX,
                source_record_ref="replacement",
                valid_from=datetime.now(UTC),
            )
        ]
    )

    with pytest.raises(PreconditionFailedError):
        project_backend.feature_relationship.bulk_upsert_current_relationships(
            [containment(a, b, run_id=run2)]
        )


@pytest.mark.contract
def test_three_step_chain_closure(project_backend: Any) -> None:
    """A→B→C→D. list_descendant_ids_of(A) returns {B, C, D}."""
    [a, b, c, d], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [
            containment(a, b, run_id=run),
            containment(b, c, run_id=run),
            containment(c, d, run_id=run),
        ]
    )
    descendants = project_backend.feature_relationship.list_descendant_ids_of(
        a, relationship_kind="spatial_containment"
    )
    assert descendants == {b, c, d}


@pytest.mark.contract
def test_list_descendant_ids_filters_by_type_in_sql(project_backend: Any) -> None:
    """``descendant_type_slug`` selects one grain out of a mixed closure,
    which lets the caller drop its own filtering pass."""
    [cell, other_cell], _, _, run = seed_group(
        project_backend, ["c_0", "c_1"], type_slug="grid_cell"
    )
    [point], _, _, _ = seed_group(project_backend, ["p_0"], type_slug="sample_point")
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [
            containment(cell, other_cell, run_id=run),
            containment(other_cell, point, run_id=run),
        ]
    )
    rel = project_backend.feature_relationship

    assert rel.list_descendant_ids_of(
        cell, relationship_kind="spatial_containment"
    ) == {other_cell, point}
    assert rel.list_descendant_ids_of(
        cell,
        relationship_kind="spatial_containment",
        descendant_type_slug="sample_point",
    ) == {point}
    assert rel.list_descendant_ids_of(
        cell, relationship_kind="spatial_containment", descendant_type_slug="grid_cell"
    ) == {other_cell}
    # A grain nothing in the closure has is empty, not everything.
    assert (
        rel.list_descendant_ids_of(
            cell, relationship_kind="spatial_containment", descendant_type_slug="poi"
        )
        == set()
    )


@pytest.mark.contract
def test_list_descendant_ids_respects_max_depth(project_backend: Any) -> None:
    """``max_depth`` caps the walk inclusively: A→B→C, depth 1 = {B}."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )
    rel = project_backend.feature_relationship
    assert rel.list_descendant_ids_of(
        a, relationship_kind="spatial_containment", max_depth=1
    ) == {b}
    assert rel.list_descendant_ids_of(a, relationship_kind="spatial_containment") == {
        b,
        c,
    }


@pytest.mark.contract
def test_list_descendant_ids_empty_for_non_transitive_kind(
    project_backend: Any,
) -> None:
    """Proximity kinds have no closure."""
    [a, b, _, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run)]
    )
    assert (
        project_backend.feature_relationship.list_descendant_ids_of(
            a, relationship_kind="network_proximity"
        )
        == set()
    )


# ---- Retirement cascades through transitive reads ----


@pytest.mark.contract
def test_retiring_middle_edge_cascades_closure(project_backend: Any) -> None:
    """A→B→C. Re-issuing (A, B) with a *new* parent X retires the old
    edge, and the transitive read follows.

    After retirement, list_descendant_ids_of(A) drops C entirely (B has
    no parent A anymore; the C still descends from B but no longer
    from A)."""
    [a, b, c, x], _, _, run = seed_features(project_backend)
    rel = project_backend.feature_relationship
    rel.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )

    # Re-parent: X→B replaces A→B.
    rel.bulk_upsert_current_relationships([containment(x, b, run_id=run)])

    # A is no longer an ancestor of B or C.
    assert rel.list_descendant_ids_of(a, relationship_kind="spatial_containment") == (
        set()
    )

    # X reaches B and (transitively) C.
    assert rel.list_descendant_ids_of(x, relationship_kind="spatial_containment") == {
        b,
        c,
    }


# ---- Cycle prevention ----


@pytest.mark.contract
def test_cycle_attempt_raises(project_backend: Any) -> None:
    """A→B is fine. Adding B→A creates a cycle for one-parent-per-child;
    the repository must reject with CycleDetectedError."""
    [a, b, _, _], _, _, run = seed_features(project_backend)
    rel = project_backend.feature_relationship
    rel.bulk_upsert_current_relationships([containment(a, b, run_id=run)])
    with pytest.raises(CycleDetectedError):
        rel.bulk_upsert_current_relationships([containment(b, a, run_id=run)])


@pytest.mark.contract
def test_self_loop_rejected(project_backend: Any) -> None:
    """A→A is the trivial cycle. Reject."""
    [a, _, _, _], _, _, run = seed_features(project_backend)
    with pytest.raises(CycleDetectedError):
        project_backend.feature_relationship.bulk_upsert_current_relationships(
            [containment(a, a, run_id=run)]
        )


# ---- Per-kind invariants ----


@pytest.mark.contract
def test_one_parent_per_child_forcontainment(project_backend: Any) -> None:
    """Containment is one-parent-per-child: re-issuing the child with
    a different parent retires the original edge."""
    [a, b, x, _], _, _, run = seed_features(project_backend)
    rel = project_backend.feature_relationship
    rel.bulk_upsert_current_relationships([containment(a, b, run_id=run)])
    rel.bulk_upsert_current_relationships([containment(x, b, run_id=run)])

    assert {p for p, c in _current_edges(project_backend) if c == b} == {x}


@pytest.mark.contract
def test_proximity_is_many_to_many_no_closure(project_backend: Any) -> None:
    """Proximity kinds: many-to-many; no closure rows generated.

    A is proximate to both B and C; closure remains empty (proximity
    is non-transitive)."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    rel = project_backend.feature_relationship

    rel.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=a,
                child_feature_id=b,
                relationship_kind="euclidean_proximity",
                relationship_metric="euclidean",
                distance_m=120.0,
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            ),
            RelationshipWrite(
                parent_feature_id=a,
                child_feature_id=c,
                relationship_kind="euclidean_proximity",
                relationship_metric="euclidean",
                distance_m=200.0,
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            ),
        ]
    )

    # The transitive read returns nothing for a non-transitive kind.
    assert rel.list_descendant_ids_of(a, relationship_kind="euclidean_proximity") == (
        set()
    )

    # Both base edges stay current: the second did not retire the first.
    assert _current_edges(project_backend, "euclidean_proximity") == {(a, b), (a, c)}


@pytest.mark.contract
def test_list_relationships_by_kind(project_backend: Any) -> None:
    """list_relationships_by_kind returns active rows of a kind."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )
    rows = project_backend.feature_relationship.list_relationships_by_kind(
        relationship_kind="spatial_containment",
        child_type_slug="grid_cell",
    )
    pairs = {(r.parent_feature_id, r.child_feature_id) for r in rows}
    assert pairs == {(a, b), (b, c)}


# ---- Orphan-retirement (doubled-grid follow-up) ----


def _orphan_grid_cells(
    backend: Any, *, ftype: FeatureTypeId, src: DataSourceId, run: IngestionRunId
) -> FeatureId:
    """Re-apply the grid_cell source with a single, disjoint record_ref under
    a NEW ingestion run. Orphan retirement keys on the ingestion run (a real
    re-apply opens a new run, which is authoritative for its source), so the
    re-apply MUST use a fresh run to retire every prior grid_cell of that
    (feature_type, source) group; returns the surviving cell's id. ``run`` is
    accepted for call-site symmetry but deliberately superseded."""
    del run
    reapply_run = ingestion_run(backend)
    [new_cell] = backend.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=ftype,
                type_slug="grid_cell",
                source_id=src,
                ingestion_run_id=reapply_run,
                geometry_wkb_hex=POLY_WKB_HEX,
                source_record_ref="g_keep",
                valid_from=datetime.now(UTC),
            )
        ]
    )
    return new_cell.id


@pytest.mark.contract
def test_relationship_read_excludes_dangling_endpoints(project_backend: Any) -> None:
    """``list_relationships_by_kind`` gates both endpoints on
    ``feature.is_current`` and honours ``child_type_slug``.

    Regression for the doubled-grid follow-up: after an orphaning feature
    re-apply retires grid cells, relationships pointing at them must not leak
    to the indicator grouping. The child-type filter must also disambiguate a
    kind shared by two loaders (region→grid_cell vs grid_cell→sample_point).
    """
    [region], _, _, r_run = seed_features(project_backend, count=1, type_slug="region")
    (g1, g2), g_ftype, g_src, g_run = seed_features(
        project_backend, count=2, type_slug="grid_cell"
    )
    [sp], _, _, sp_run = seed_features(
        project_backend, count=1, type_slug="sample_point"
    )

    rel_repo = project_backend.feature_relationship
    rel_repo.bulk_upsert_current_relationships(
        [
            containment(region, g1, run_id=r_run),
            containment(region, g2, run_id=r_run),
            containment(g1, sp, run_id=sp_run),
        ]
    )

    # child_type_slug honoured: each query returns only its own pair.
    cells = rel_repo.list_relationships_by_kind(
        relationship_kind="spatial_containment", child_type_slug="grid_cell"
    )
    assert {r.child_feature_id for r in cells} == {g1, g2}
    pts = rel_repo.list_relationships_by_kind(
        relationship_kind="spatial_containment", child_type_slug="sample_point"
    )
    assert {r.child_feature_id for r in pts} == {sp}

    # Orphaning re-apply retires g1, g2.
    _orphan_grid_cells(project_backend, ftype=g_ftype, src=g_src, run=g_run)

    # region→g1, region→g2 now dangle (children retired) → excluded.
    assert (
        rel_repo.list_relationships_by_kind(
            relationship_kind="spatial_containment", child_type_slug="grid_cell"
        )
        == []
    )
    # g1→sp dangles (parent retired) → excluded.
    assert (
        rel_repo.list_relationships_by_kind(
            relationship_kind="spatial_containment", child_type_slug="sample_point"
        )
        == []
    )


@pytest.mark.contract
def test_orphan_relationships_and_closure_retired_on_reapply(
    project_backend: Any,
) -> None:
    """The endpoint-validity sweep retires base relationships whose endpoint
    feature was retired by an orphaning re-apply, while leaving relationships
    among still-current features intact.

    Observed through an empty scenario: the overlay read starts from every
    current baseline edge of the kind WITHOUT gating on ``feature.is_current``
    — so a surviving dangling row would show up if the sweep didn't run.
    """
    [region], _, _, r_run = seed_features(project_backend, count=1, type_slug="region")
    (g1, g2), g_ftype, g_src, g_run = seed_features(
        project_backend, count=2, type_slug="grid_cell"
    )
    rel_repo = project_backend.feature_relationship
    rel_repo.bulk_upsert_current_relationships(
        [
            containment(region, g1, run_id=r_run),
            containment(region, g2, run_id=r_run),
        ]
    )

    # Orphan g1 + g2 (disjoint ref set), then write a relationship among
    # still-current features to trigger the sweep.
    g_keep = _orphan_grid_cells(project_backend, ftype=g_ftype, src=g_src, run=g_run)
    rel_repo.bulk_upsert_current_relationships(
        [containment(region, g_keep, run_id=r_run)]
    )

    # Base relationships: dangling region→g1/g2 retired (the per-child retire
    # never touched them — only the sweep does); only g_keep remains.
    empty_scenario = project_backend.scenario.create_scenario(
        project_id=project_backend.contract_project_id,
        name="no-deltas",
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    children = rel_repo.list_relationships_by_kind(
        relationship_kind="spatial_containment",
        child_type_slug="",
        scenario_id=empty_scenario,
    )
    assert {r.child_feature_id for r in children} == {g_keep}

    # Transitive: descendants of region exclude the retired cells.
    assert rel_repo.list_descendant_ids_of(
        region, relationship_kind="spatial_containment"
    ) == {g_keep}


# ---- Scenario-aware reads deferred ----


# Scenario overlay on FeatureRelationship reads is now implemented
# in slice 6c; see tests/contract/test_relationship_overlay_contract.py
# for behavioral coverage.
