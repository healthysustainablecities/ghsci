"""Tier 3 — atomicity + integrity guarantees on DuckDB write paths.

Regression tests for the Codex adversarial review findings on M4:

* Bulk feature insert must roll back on partial failure (no silently
  retired rows when the replacement insert fails).
* Bulk observation upsert must roll back on partial failure.
* Bulk relationship upsert must roll back base + closure rows
  together when item N raises mid-batch.
* IndicatorResult must reject feature_ids that don't exist in
  curated.feature (the SQL FK was dropped because DuckDB v1.x can't
  UPDATE FK-referenced parents; replaced by application-layer check).

Memory backend skips the failures it cannot reproduce — invalid WKB
has no analog (no parser), and the value-column-union check is
enforced by Pydantic at construction time, before the bulk method is
even called.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

# Failure-injection tests for the duckdb adapter need to assert on
# ``duckdb.Error`` directly. The TID251 ban exists to keep domain code
# from coupling to duckdb; this test is exercising the duckdb adapter
# specifically and is the legitimate exception.
import duckdb  # noqa: TID251
import pytest

from ghsci.storage.errors import (
    CycleDetectedError,
    NotFoundError,
)
from ghsci.storage.ids import (
    ConfigSnapshotId,
    DataSourceId,
    FeatureId,
    FeatureTypeId,
    IngestionRunId,
    ProjectId,
    TaskId,
)
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.indicator_catalog import (
    CatalogManifest,
    IndicatorDefinitionRow,
)
from ghsci.storage.interfaces.indicator_result import IndicatorResultRow
from ghsci.storage.interfaces.observation import ObservationWrite

_POLY_WKB_HEX = (
    "0103000000010000000500000000000000000000000000000000000000"
    "000000000000F03F00000000000000000000000000000000000000000000F03F"
    "000000000000F03F0000000000000000000000000000F03F0000000000000000"
)


@pytest.fixture(params=["memory", "duckdb"], ids=["memory", "duckdb"])
def project_backend(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[tuple[Any, str]]:
    kind: str = request.param
    if kind == "memory":
        from ghsci.storage.memory import MemoryBackend

        yield MemoryBackend().open_project_backend(ProjectId(uuid4())), kind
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
            yield backend.open_project_backend(ProjectId(uuid4())), kind
        finally:
            backend.close()


@pytest.mark.contract
def test_unit_of_work_commits_multiple_writes(
    project_backend: tuple[Any, str],
) -> None:
    """A multi-write sequence inside ``unit_of_work()`` commits as one unit —
    after the block every write is visible (both backends). This is the
    backend-agnostic transactional seam the resolver's provisioning uses."""
    backend, _kind = project_backend
    with backend.unit_of_work():
        backend.feature_type.upsert_feature_type(
            type_slug="uow_a", name="A", geometry_family="point"
        )
        backend.feature_type.upsert_feature_type(
            type_slug="uow_b", name="B", geometry_family="point"
        )
    slugs = {ft.type_slug for ft in backend.feature_type.list()}
    assert {"uow_a", "uow_b"} <= slugs


@pytest.mark.contract
def test_unit_of_work_rolls_back_on_error(
    project_backend: tuple[Any, str],
) -> None:
    """An exception inside ``unit_of_work()`` rolls back every write in the block
    (DuckDB) — the reentrant ``atomic()`` defers the commit to the outermost
    boundary. The in-memory backend mutates dicts (statement-atomic, no rollback)
    — documented asymmetry — so it skips, mirroring the other atomicity
    contracts."""
    backend, kind = project_backend
    if kind == "memory":
        pytest.skip(
            "rollback semantics are duckdb-specific; the in-memory backend "
            "mutates dicts directly (see src/ghsci/storage/memory/__init__.py)"
        )

    class _Boom(RuntimeError):
        pass

    with pytest.raises(_Boom):  # noqa: PT012 — assert rollback after the block
        with backend.unit_of_work():
            backend.feature_type.upsert_feature_type(
                type_slug="uow_rollback", name="R", geometry_family="point"
            )
            raise _Boom

    with pytest.raises(NotFoundError):
        backend.feature_type.get_by_slug("uow_rollback")


def _seed_ftype_src(
    backend: Any,
) -> tuple[FeatureTypeId, DataSourceId, IngestionRunId]:
    ftype = backend.feature_type.upsert_feature_type(
        type_slug="cell",
        name="Cell",
        geometry_family="polygon",
    )
    source = backend.source_catalog.register_or_get_source(
        slot_name="population",
        provider="x",
        storage_type="raster",
        integration_role="population",
        loader="x",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "x",
            "attribution": "x",
            "license": "CC0-1.0",
            "citations": ["x"],
        },
    )
    return ftype.id, source.id, IngestionRunId(uuid4())


def _feat(
    ftype: FeatureTypeId,
    src: DataSourceId,
    run: IngestionRunId,
    *,
    ref: str = "r1",
    wkb: str = _POLY_WKB_HEX,
) -> FeatureWrite:
    return FeatureWrite(
        feature_type_id=ftype,
        type_slug="cell",
        source_id=src,
        ingestion_run_id=run,
        geometry_wkb_hex=wkb,
        source_record_ref=ref,
        valid_from=datetime.now(UTC),
    )


def _obs(
    feature_id: FeatureId,
    src: DataSourceId,
    run: IngestionRunId,
    *,
    value: float = 1.0,
) -> ObservationWrite:
    return ObservationWrite(
        feature_id=feature_id,
        source_id=src,
        ingestion_run_id=run,
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=value,
        valid_from=datetime.now(UTC),
    )


# ---- Feature: bad WKB rolls back ------------------------------------


@pytest.mark.contract
def test_feature_bulk_insert_rolls_back_on_invalid_wkb(
    project_backend: tuple[Any, str],
) -> None:
    backend, kind = project_backend
    if kind == "memory":
        pytest.skip("memory backend has no WKB parser; failure mode N/A")

    ftype, src, run = _seed_ftype_src(backend)
    [orig] = backend.feature.bulk_insert_features([_feat(ftype, src, run)])
    assert orig.is_current is True

    with pytest.raises(duckdb.Error):  # ST_GeomFromHEXWKB raises on bad hex
        backend.feature.bulk_insert_features(
            [_feat(ftype, src, run, ref="r1", wkb="00")]
        )

    # The original row must still be the only current row — retire-
    # then-insert must have rolled back together.
    listed = backend.feature.list_current_features()
    assert {r.id for r in listed} == {orig.id}
    assert listed[0].is_current is True


# ---- Observation: value-column-union violation rolls back -----------


@pytest.mark.contract
def test_observation_bulk_upsert_rolls_back_on_value_constraint(
    project_backend: tuple[Any, str],
) -> None:
    backend, kind = project_backend
    if kind == "memory":
        pytest.skip(
            "memory backend rejects bad ObservationWrite at Pydantic "
            "construction; no mid-batch failure to test"
        )

    ftype, src, run = _seed_ftype_src(backend)
    [feat] = backend.feature.bulk_insert_features([_feat(ftype, src, run)])
    [orig] = backend.observation.bulk_upsert_current_observations(
        [_obs(feat.id, src, run, value=10.0)]
    )

    # Build a malformed write that bypasses Pydantic validation by
    # constructing via model_construct (no value populated, quality_flag
    # is the default 'ok' — violates the value-column-union CHECK on
    # the DuckDB side).
    bad = ObservationWrite.model_construct(
        feature_id=feat.id,
        source_id=src,
        ingestion_run_id=run,
        attribute_key="population_total",
        value_type="numeric",
        value_numeric=None,
        value_text=None,
        value_json=None,
        unit=None,
        quality_flag="ok",
        confidence=None,
        lineage_json={},
        valid_from=datetime.now(UTC),
    )
    with pytest.raises(duckdb.Error):
        backend.observation.bulk_upsert_current_observations([bad])

    # Original observation must still be current.
    listed = backend.observation.list_for_feature(feat.id)
    assert {r.id for r in listed} == {orig.id}
    assert listed[0].value_numeric == 10.0


# ---- Relationship: cycle in mid-batch rolls back the partial work ---


@pytest.mark.contract
def test_relationship_write_rolls_back_closure_on_cycle_in_batch(
    project_backend: tuple[Any, str],
) -> None:
    """Batch contains a valid edge (X→Y) followed by a cycle-forming
    edge (B→A) given baseline A→B. The cycle check on the second item
    must roll back the X→Y insert that just landed."""
    backend, kind = project_backend
    if kind == "memory":
        pytest.skip(
            "rollback semantics are duckdb-specific; the in-memory "
            "backend mutates dicts directly and would need deepcopy-"
            "based rollback (out of scope per plan, see "
            "src/ghsci/storage/memory/__init__.py docstring)"
        )
    ftype, src, run = _seed_ftype_src(backend)
    [a, b, x, y] = backend.feature.bulk_insert_features(
        [_feat(ftype, src, run, ref=ref) for ref in ("a", "b", "x", "y")]
    )
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=a.id,
                child_feature_id=b.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
        ]
    )

    valid = RelationshipWrite(
        parent_feature_id=x.id,
        child_feature_id=y.id,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=run,
        valid_from=datetime.now(UTC),
    )
    cycle = RelationshipWrite(
        parent_feature_id=b.id,
        child_feature_id=a.id,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=run,
        valid_from=datetime.now(UTC),
    )

    with pytest.raises(CycleDetectedError):
        backend.feature_relationship.bulk_upsert_current_relationships([valid, cycle])

    # The (X, Y) edge inserted in item 0 must have rolled back along
    # with the cycle attempt — it should not appear as a child of X.
    children = backend.feature_relationship.list_children_of(
        x.id, relationship_kind="spatial_containment"
    )
    assert children == []

    # Baseline A→B is unchanged.
    base_children = backend.feature_relationship.list_children_of(
        a.id, relationship_kind="spatial_containment"
    )
    assert {c.child_feature_id for c in base_children} == {b.id}


# ---- IndicatorResult: unknown feature_id rejected -------------------


def _seed_indicator(backend: Any) -> None:
    backend.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug="pop_per_sqkm",
                    name="Pop",
                    version="v1",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="ghsci.indicators:pop",
                    result_grain="feature",
                    value_type="numeric",
                    synced_at=datetime.now(UTC),
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash=f"h-{uuid4().hex[:6]}",
        )
    )


# ---- Catalog re-sync after dependent rows exist ---------------------


@pytest.mark.contract
def test_indicator_catalog_resyncs_after_results_recorded(
    project_backend: tuple[Any, str],
) -> None:
    """Re-syncing the indicator catalog after at least one
    ``indicator_result_set`` references a definition must succeed.

    Regression for the Codex finding: the prior implementation did
    DELETE+INSERT, which DuckDB rejects (FK from result_set.indicator_slug
    blocks DELETE on the parent). New implementation upserts via
    ON CONFLICT.
    """
    backend, _ = project_backend
    _seed_indicator(backend)
    ftype, src, run = _seed_ftype_src(backend)
    [feat] = backend.feature.bulk_insert_features([_feat(ftype, src, run)])
    feat_id = feat.id
    rs = backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-resync",
        code_version="test",
    )
    backend.indicator_result.write_indicator_results(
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

    # Re-sync with a modified definition (different name) — must
    # succeed even though indicator_result_set already references the
    # slug.
    backend.indicator_catalog.sync(
        CatalogManifest(
            definitions=[
                IndicatorDefinitionRow(
                    slug="pop_per_sqkm",
                    name="Population per square km (renamed)",
                    version="v2",
                    status="active",
                    computation_kind="direct",
                    implementation_ref="ghsci.indicators:pop",
                    result_grain="feature",
                    value_type="numeric",
                    synced_at=datetime.now(UTC),
                )
            ],
            inputs=[],
            dependencies=[],
            manifest_hash=f"h-resync-{uuid4().hex[:6]}",
        )
    )
    got = backend.indicator_catalog.get("pop_per_sqkm")
    assert got.name == "Population per square km (renamed)"
    assert got.version == "v2"


@pytest.mark.contract
def test_report_catalog_resyncs_after_runs_recorded(
    project_backend: tuple[Any, str],
) -> None:
    """Re-syncing the report catalog after a report_run references a
    definition must succeed (same DuckDB FK restriction as
    indicator_catalog)."""
    from ghsci.storage.interfaces.report import ReportDefinitionRow

    backend, _ = project_backend
    backend.report_catalog.sync(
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
    backend.report_run.open_report_run(
        report_slug="policy",
        task_id=TaskId(uuid4()),
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        language="en",
        parameters_json={},
    )

    # Re-sync with a renamed definition. Must succeed.
    backend.report_catalog.sync(
        [
            ReportDefinitionRow(
                slug="policy",
                name="Policy (renamed)",
                output_kind="pdf",
                languages_supported=["en", "es"],
                synced_at=datetime.now(UTC),
            )
        ]
    )
    got = backend.report_catalog.get("policy")
    assert got.name == "Policy (renamed)"
    assert got.languages_supported == ["en", "es"]


# ---- Closure cross-product correctness ------------------------------


@pytest.mark.contract
def test_closure_cross_product_retires_on_edge_removal(
    project_backend: tuple[Any, str],
) -> None:
    """Cross-product closure rows produced by inserting a "bridge"
    edge B→C between two existing chains (A→B and C→D) must retire
    when B→C is later removed.

    Regression for the Codex closure-path bug: the prior algorithm
    stored path = path_x + path_y[1:] which dropped C from the cross-
    product path, so _retire_closure_for_edge(B, C) failed to match
    the (A, D) closure row by adjacent (B, C), leaving stale
    descendants/ancestors visible after retirement.
    """
    backend, _ = project_backend
    ftype, src, run = _seed_ftype_src(backend)
    [a, b, c, d] = backend.feature.bulk_insert_features(
        [_feat(ftype, src, run, ref=ref) for ref in ("a", "b", "c", "d")]
    )

    # Two disjoint chains: A→B and C→D.
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=a.id,
                child_feature_id=b.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            ),
            RelationshipWrite(
                parent_feature_id=c.id,
                child_feature_id=d.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            ),
        ]
    )

    # Bridge edge B→C: cross-product produces (A, D) closure row.
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=b.id,
                child_feature_id=c.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
        ]
    )

    # Sanity: A reaches D.
    desc = backend.feature_relationship.list_descendants_of(
        a.id, relationship_kind="spatial_containment"
    )
    assert d.id in {r.child_feature_id for r in desc}

    # Now retire B→C by re-parenting C under a fresh feature so the
    # B→C relationship is superseded. The simplest trigger: re-issue
    # the (A, B) edge into a different parent. But containment is one-
    # parent-per-child; a cleaner trigger is to retire B→C by issuing
    # a different parent for C. We re-issue C under A directly, which
    # retires C's prior parent (B).
    backend.feature_relationship.bulk_upsert_current_relationships(
        [
            RelationshipWrite(
                parent_feature_id=a.id,
                child_feature_id=c.id,
                relationship_kind="spatial_containment",
                derived_from_ingestion_run_id=run,
                valid_from=datetime.now(UTC),
            )
        ]
    )

    # After retiring B→C, the (A, D) closure path should also be
    # retired — A still reaches D through the new A→C→D path, but
    # that's a *new* closure row; the old (A, D) row whose path went
    # through B→C must no longer be current.
    desc_after = backend.feature_relationship.list_descendants_of(
        a.id, relationship_kind="spatial_containment"
    )
    # A's descendants should still include {b, c, d} but via the
    # new A→C→D chain — not via the stale B→C bridge.
    assert {r.child_feature_id for r in desc_after} == {b.id, c.id, d.id}

    # B's descendants should no longer include C or D — B→C was retired.
    b_desc = backend.feature_relationship.list_descendants_of(
        b.id, relationship_kind="spatial_containment"
    )
    assert {r.child_feature_id for r in b_desc} == set()


# ---- IndicatorResult: unknown feature_id rejected -------------------


@pytest.mark.contract
def test_nested_atomic_rolls_back_outer_on_inner_raise(
    project_backend: tuple[Any, str],
) -> None:
    """Reentrant atomic(): an exception inside an inner atomic() block
    must propagate and roll back the OUTER transaction's writes too.

    Regression for the slice-2 reentrancy capability — previously
    atomic() was "must not nest"; now nesting is supported, so a
    failing inner block must still rollback everything since the
    outer enter."""
    backend, kind = project_backend
    if kind == "memory":
        pytest.skip("rollback semantics are duckdb-specific")

    from ghsci.storage.duckdb.transactions import atomic

    ftype, src, run = _seed_ftype_src(backend)
    [seed] = backend.feature.bulk_insert_features([_feat(ftype, src, run, ref="a")])
    assert seed.is_current is True

    con = backend.feature._con  # noqa: SLF001 — atomic primitive testing

    with pytest.raises(duckdb.Error):
        with atomic(con):
            # Outer transaction: inserts a fresh row directly.
            con.execute(
                "INSERT INTO curated.feature ("
                " id, feature_type_id, type_slug, source_id, ingestion_run_id, "
                " geometry, source_record_ref, attributes_json, valid_from, "
                " is_current, created_at) "
                "VALUES (gen_random_uuid(), ?, 'cell', ?, ?, "
                "        ST_GeomFromHEXWKB(?), 'inside_outer', '{}', "
                "        CURRENT_TIMESTAMP, TRUE, CURRENT_TIMESTAMP)",
                [str(ftype), str(src), str(run), _POLY_WKB_HEX],
            )
            # Nested inner atomic — the body raises a constraint error.
            with atomic(con):
                con.execute(
                    "INSERT INTO curated.feature ("
                    " id, feature_type_id, type_slug, source_id, "
                    " ingestion_run_id, geometry, source_record_ref, "
                    " attributes_json, valid_from, is_current, created_at) "
                    "VALUES (gen_random_uuid(), ?, 'cell', ?, ?, "
                    "        ST_GeomFromHEXWKB(?), 'inside_inner', '{}', "
                    "        CURRENT_TIMESTAMP, TRUE, CURRENT_TIMESTAMP)",
                    [str(ftype), str(src), str(run), "00"],  # bad WKB
                )

    # The seed row from before the outer atomic survives. The outer
    # row written before the inner-raise must NOT survive.
    listed = backend.feature.list_current_features()
    assert {r.source_record_ref for r in listed} == {"a"}


@pytest.mark.contract
def test_apply_curated_write_batch_atomic_across_lists(
    project_backend: tuple[Any, str],
) -> None:
    """apply_curated_write_batch wraps features+observations+
    relationships in one outer atomic on DuckDB; a failure in the
    relationships pass must roll back the features and observations
    that landed earlier in the batch."""
    backend, kind = project_backend
    if kind == "memory":
        pytest.skip(
            "memory backend has no transactional rollback — "
            "the asymmetry is documented in src/ghsci/storage/memory/"
            "__init__.py"
        )

    from ghsci.loaders.types import CuratedWriteBatch
    from ghsci.storage.interfaces.feature_relationship import RelationshipWrite

    ftype, src, run = _seed_ftype_src(backend)
    feat_a = _feat(ftype, src, run, ref="a")
    feat_b = _feat(ftype, src, run, ref="b")
    # Cycle-attempting self-loop on relationship triggers a runtime
    # validation error in the relationship repo; the outer atomic
    # block rolls back the features that were written earlier.
    bogus_id = uuid4()
    bad_rel = RelationshipWrite(
        parent_feature_id=FeatureId(bogus_id),
        child_feature_id=FeatureId(bogus_id),
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=run,
        valid_from=datetime.now(UTC),
    )

    batch = CuratedWriteBatch(
        features=[feat_a, feat_b],
        observations=[],
        relationships=[bad_rel],
    )
    with pytest.raises(CycleDetectedError):
        backend.apply_curated_write_batch(batch)

    # Neither feat_a nor feat_b should be visible — the whole batch
    # rolled back.
    listed = backend.feature.list_current_features()
    assert listed == []


@pytest.mark.contract
def test_relationship_rejects_unknown_feature_id(
    project_backend: tuple[Any, str],
) -> None:
    """``bulk_upsert_current_relationships`` mirrors
    ``write_indicator_results``: parent/child feature_ids must exist
    in curated.feature. The SQL FK was dropped (DuckDB v1.x
    UPDATE-on-FK-referenced-parent blocker, migration 0003); both
    backends enforce the integrity at the application layer."""
    from ghsci.storage.errors import NotFoundError
    from ghsci.storage.interfaces.feature_relationship import RelationshipWrite

    backend, _ = project_backend
    ftype, src, run = _seed_ftype_src(backend)
    [feat] = backend.feature.bulk_insert_features([_feat(ftype, src, run)])

    # parent exists; child is a fresh (unknown) UUID.
    bogus = FeatureId(uuid4())
    bad = RelationshipWrite(
        parent_feature_id=feat.id,
        child_feature_id=bogus,
        relationship_kind="spatial_containment",
        derived_from_ingestion_run_id=run,
        valid_from=datetime.now(UTC),
    )
    with pytest.raises(NotFoundError, match="unknown feature_id"):
        backend.feature_relationship.bulk_upsert_current_relationships([bad])

    # No relationship landed.
    children = backend.feature_relationship.list_children_of(
        feat.id, relationship_kind="spatial_containment"
    )
    assert children == []


@pytest.mark.contract
def test_feature_bulk_insert_rejects_duplicate_caller_ids(
    project_backend: tuple[Any, str],
) -> None:
    """A caller-provided FeatureWrite.id must be unique within one
    batch. DuckDB would reject mid-batch with a PK ConstraintException
    (already after some rows retired); memory would silently
    overwrite. Both backends now front-load the duplicate check and
    raise PreconditionFailedError before any state mutation."""
    from ghsci.storage.errors import PreconditionFailedError

    backend, _ = project_backend
    ftype, src, run = _seed_ftype_src(backend)

    duplicate_id = FeatureId(uuid4())
    a = _feat(ftype, src, run, ref="a")
    b = _feat(ftype, src, run, ref="b")
    a_with_id = a.model_copy(update={"id": duplicate_id})
    b_with_id = b.model_copy(update={"id": duplicate_id})

    with pytest.raises(PreconditionFailedError, match="duplicate"):
        backend.feature.bulk_insert_features([a_with_id, b_with_id])

    # No features landed (front-loaded check before any retire/insert).
    assert backend.feature.list_current_features() == []


@pytest.mark.contract
def test_indicator_results_reject_unknown_feature_id(
    project_backend: tuple[Any, str],
) -> None:
    backend, _ = project_backend
    _seed_indicator(backend)
    rs = backend.indicator_result.open_result_set(
        indicator_slug="pop_per_sqkm",
        task_id=TaskId(uuid4()),
        scenario_id=None,
        config_snapshot_id=ConfigSnapshotId(uuid4()),
        parameters_hash="h",
        parameters_json={},
        input_fingerprint="fp-fk",
        code_version="test",
    )

    bogus = FeatureId(uuid4())
    with pytest.raises(NotFoundError):
        backend.indicator_result.write_indicator_results(
            rs.id,
            [
                IndicatorResultRow(
                    result_set_id=rs.id,
                    feature_id=bogus,
                    value_type="numeric",
                    value_numeric=42.0,
                    computed_at=datetime.now(UTC),
                )
            ],
        )

    # Result set still empty; no orphan row landed.
    assert backend.indicator_result.list_results(rs.id) == []
