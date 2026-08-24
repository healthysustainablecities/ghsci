"""Tier 3 — FeatureRelationship transitive-read + write invariants.

Parametrized over the registered storage backends.

Invariants under test (per ``06_CANONICAL_DATA_MODEL.md``
``curated.feature_relationship``):

* ``spatial_containment`` (transitive): one parent per child; depth-N
  descendants/ancestors are recomputed on read (no materialized closure
  table — see ``docs/ARCH_REMEDIATION_PLAN_2026-06-14.md`` P1-03').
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
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from tests._support.backends import open_backend
from tests._support.relationship_fixtures import (
    POLY_WKB_HEX,
    containment,
    seed_features,
    seed_group,
)


@pytest.fixture
def project_backend(backend_kind: str, tmp_path: Path) -> Iterator[Any]:
    with open_backend(backend_kind, tmp_path) as b:
        yield b.open_project_backend(ProjectId(uuid4()))


# ---- Containment writes + closure maintenance ----


@pytest.mark.contract
def test_single_edge_creates_one_closure_row(project_backend: Any) -> None:
    """Insert (A, B). Closure must contain exactly one row at depth 1."""
    [a, b], _, _, run = seed_features(project_backend, count=2)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run)]
    )

    descendants = project_backend.feature_relationship.list_descendants_of(
        a, relationship_kind="spatial_containment"
    )
    assert {r.child_feature_id for r in descendants} == {b}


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


@pytest.mark.contract
def test_direct_relationship_write_to_retired_feature_fails(
    project_backend: Any,
) -> None:
    [a, b], ftype, src, run = seed_features(project_backend, count=2)
    # A disjoint new-run batch retires the original features for this
    # feature_type/source group.
    run2 = IngestionRunId(uuid4())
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
def test_two_step_chain_closure(project_backend: Any) -> None:
    """A→B→C. Closure must include (A, C) at depth 2 in addition to
    (A, B) and (B, C)."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )

    descendants_of_a = project_backend.feature_relationship.list_descendants_of(
        a, relationship_kind="spatial_containment"
    )
    descendants = {r.child_feature_id for r in descendants_of_a}
    assert descendants == {b, c}


@pytest.mark.contract
def test_three_step_chain_closure(project_backend: Any) -> None:
    """A→B→C→D. list_descendants_of(A) returns {B, C, D}."""
    [a, b, c, d], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [
            containment(a, b, run_id=run),
            containment(b, c, run_id=run),
            containment(c, d, run_id=run),
        ]
    )
    descendants = project_backend.feature_relationship.list_descendants_of(
        a, relationship_kind="spatial_containment"
    )
    assert {r.child_feature_id for r in descendants} == {b, c, d}


@pytest.mark.contract
def test_list_ancestors_walks_closure(project_backend: Any) -> None:
    """A→B→C. list_ancestors_of(C) returns {B, A}."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )
    ancestors = project_backend.feature_relationship.list_ancestors_of(
        c, relationship_kind="spatial_containment"
    )
    assert {r.parent_feature_id for r in ancestors} == {a, b}


@pytest.mark.contract
def test_list_descendants_max_depth_filter(project_backend: Any) -> None:
    """A→B→C. With max_depth=1, only B is returned."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )
    direct = project_backend.feature_relationship.list_descendants_of(
        a, relationship_kind="spatial_containment", max_depth=1
    )
    assert {r.child_feature_id for r in direct} == {b}


@pytest.mark.contract
def test_list_descendant_ids_matches_list_descendants(project_backend: Any) -> None:
    """The id-only closure is the same set as the row-returning one.

    This is the equivalence the reporting-scope read depends on: it swapped
    ``list_descendants_of`` + a Python intersection for
    ``list_descendant_ids_of``, so any divergence silently changes which
    features an indicator publishes.
    """
    [a, b, c, d], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [
            containment(a, b, run_id=run),
            containment(b, c, run_id=run),
            containment(c, d, run_id=run),
        ]
    )
    rel = project_backend.feature_relationship
    rows = rel.list_descendants_of(a, relationship_kind="spatial_containment")
    ids = rel.list_descendant_ids_of(a, relationship_kind="spatial_containment")
    assert ids == {r.child_feature_id for r in rows} == {b, c, d}


@pytest.mark.contract
def test_list_descendant_ids_filters_by_type_in_sql(project_backend: Any) -> None:
    """``descendant_type_slug`` selects one grain out of a mixed closure.

    ``list_descendants_of`` ignores the same argument and returns every node,
    so this is the behaviour that lets the caller drop its own filtering pass.
    """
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
    """Same depth semantics as ``list_descendants_of``: A→B→C, depth 1 = {B}."""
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
    """Proximity kinds have no closure, matching ``list_descendants_of``."""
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


@pytest.mark.contract
def test_list_children_of_is_depth_one(project_backend: Any) -> None:
    """list_children_of returns only direct children regardless of closure."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )
    direct_children = project_backend.feature_relationship.list_children_of(
        a, relationship_kind="spatial_containment"
    )
    assert {r.child_feature_id for r in direct_children} == {b}


@pytest.mark.contract
def test_list_parent_of_returns_direct_parent(project_backend: Any) -> None:
    """One-parent-per-child kind: list_parent_of returns the single
    direct parent, not the root ancestor."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [containment(a, b, run_id=run), containment(b, c, run_id=run)]
    )
    parent = project_backend.feature_relationship.list_parent_of(
        c, relationship_kind="spatial_containment"
    )
    assert parent is not None
    assert parent.parent_feature_id == b


@pytest.mark.contract
def test_list_parent_of_no_parent_returns_none(project_backend: Any) -> None:
    [a, _, _, _], _, _, _ = seed_features(project_backend)
    parent = project_backend.feature_relationship.list_parent_of(
        a, relationship_kind="spatial_containment"
    )
    assert parent is None


# ---- Retirement cascades through closure ----


@pytest.mark.contract
def test_retiring_middle_edge_cascades_closure(project_backend: Any) -> None:
    """A→B→C. Re-issuing (A, B) with a *new* parent X retires the old
    edge; closure rows depending on the retired edge must be retired.

    Specifically: the (A, C) closure row depended on the A→B edge.
    After retirement, list_descendants_of(A) drops C entirely (B has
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
    a_descs = rel.list_descendants_of(a, relationship_kind="spatial_containment")
    assert {r.child_feature_id for r in a_descs} == set()

    # X reaches B and (transitively) C.
    x_descs = rel.list_descendants_of(x, relationship_kind="spatial_containment")
    assert {r.child_feature_id for r in x_descs} == {b, c}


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

    parent = rel.list_parent_of(b, relationship_kind="spatial_containment")
    assert parent is not None
    assert parent.parent_feature_id == x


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

    # list_descendants_of (which reads the closure) returns nothing for
    # a non-transitive kind.
    transitive = rel.list_descendants_of(a, relationship_kind="euclidean_proximity")
    assert transitive == []

    # list_proximate (which reads base relationships) sees both.
    proximate = rel.list_proximate(
        source_feature_id=a,
        relationship_kind="euclidean_proximity",
        relationship_metric="euclidean",
        max_distance_m=300.0,
    )
    assert {r.child_feature_id for r in proximate} == {b, c}


@pytest.mark.contract
def test_proximity_distance_filter(project_backend: Any) -> None:
    """list_proximate respects max_distance_m."""
    [a, b, c, _], _, _, run = seed_features(project_backend)
    project_backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=a,
                child_feature_id=b,
                relationship_kind="euclidean_proximity",
                relationship_metric="euclidean",
                distance_m=100.0,
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            ),
            RelationshipWrite(
                parent_feature_id=a,
                child_feature_id=c,
                relationship_kind="euclidean_proximity",
                relationship_metric="euclidean",
                distance_m=500.0,
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            ),
        ]
    )
    near = project_backend.feature_relationship.list_proximate(
        source_feature_id=a,
        relationship_kind="euclidean_proximity",
        relationship_metric="euclidean",
        max_distance_m=200.0,
    )
    assert {r.child_feature_id for r in near} == {b}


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
    reapply_run = IngestionRunId(uuid4())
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
    """The endpoint-validity sweep retires base relationships AND closure
    rows whose endpoint feature was retired by an orphaning re-apply, while
    leaving relationships among still-current features intact.

    Observed via ``list_children_of`` / ``list_descendants_of``, which read
    the relationship/closure tables WITHOUT gating on ``feature.is_current``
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
    children = rel_repo.list_children_of(
        region, relationship_kind="spatial_containment"
    )
    assert {r.child_feature_id for r in children} == {g_keep}

    # Closure: descendants of region exclude the retired cells.
    descendants = rel_repo.list_descendants_of(
        region, relationship_kind="spatial_containment"
    )
    assert {r.child_feature_id for r in descendants} == {g_keep}


# ---- Scenario-aware reads deferred ----


# Scenario overlay on FeatureRelationship reads is now implemented
# in slice 6c; see tests/contract/test_relationship_overlay_contract.py
# for behavioral coverage.
