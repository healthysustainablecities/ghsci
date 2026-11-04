"""Transactional invalidation contract for indicator input generations."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ghsci.storage.duckdb.input_generation import (
    bump_generations,
    feature_term,
    read_generation,
)
from ghsci.storage.ids import ConfigSnapshotId, DataSourceId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import open_backend, open_project

_NOW = datetime.now(UTC)
# Canonical little-endian WKB for POINT (0 0): one byte of byte order,
# four bytes of geometry type, then two eight-byte coordinates.
_POINT = "010100000000000000000000000000000000000000"


def _seed(pb: Any) -> tuple[Any, Any, Any, Any, Any]:
    grid_type = pb.feature_type.upsert_feature_type(
        type_slug="grid_cell", name="Grid", geometry_family="point"
    )
    point_type = pb.feature_type.upsert_feature_type(
        type_slug="sample_point",
        name="Point",
        geometry_family="point",
        parent_type_slug="grid_cell",
    )
    source = pb.source_catalog.register_or_get_source(
        slot_name="generation-contract",
        provider="synthetic",
        storage_type="vector",
        integration_role="custom",
        loader="generation-contract",
        upstream_version="v1",
        preset_id=None,
        citation={
            "title": "Generation contract",
            "attribution": "tests",
            "license": "CC0-1.0",
            "citations": ["tests"],
        },
    )
    run = pb.ingestion_run.start_ingestion_run(
        source_id=source.id,
        orchestrator="tests",
        phase_run_id=RunId(uuid4()),
        transformation_step="derive",
        code_version="test",
        idempotency_key=f"generation-{uuid4()}",
        source_content_sha256=None,
        parameters_json={},
        config_snapshot_id=ConfigSnapshotId(uuid4()),
    )
    [grid] = pb.feature.bulk_insert_features(
        [
            FeatureWrite(
                feature_type_id=grid_type.id,
                type_slug="grid_cell",
                source_id=source.id,
                ingestion_run_id=run.id,
                geometry_wkb_hex=_POINT,
                source_record_ref="grid",
                valid_from=_NOW,
            )
        ]
    )
    point_write = FeatureWrite(
        feature_type_id=point_type.id,
        type_slug="sample_point",
        source_id=source.id,
        ingestion_run_id=run.id,
        geometry_wkb_hex=_POINT,
        source_record_ref="point",
        valid_from=_NOW,
    )
    [point] = pb.feature.bulk_insert_features([point_write])
    return grid, point, point_write, source, run


@pytest.mark.contract
def test_feature_generation_is_stable_for_noop_and_changes_for_mutation(
    backend_kind: str,
    tmp_path: Path,
) -> None:
    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        _, _, point_write, _, _ = _seed(pb)
        first = pb.feature.digest_current_features(feature_type_slug="sample_point")

        pb.feature.bulk_insert_features([point_write])
        assert (
            pb.feature.digest_current_features(feature_type_slug="sample_point")
            == first
        )

        changed = point_write.model_copy(update={"attributes_json": {"changed": True}})
        pb.feature.bulk_insert_features([changed])
        assert (
            pb.feature.digest_current_features(feature_type_slug="sample_point")
            != first
        )


@pytest.mark.contract
def test_observation_and_relationship_generations_are_scoped(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        grid, point, _, source, run = _seed(pb)

        def observation(key: str, value: float) -> ObservationWrite:
            return ObservationWrite(
                feature_id=point.id,
                source_id=source.id,
                ingestion_run_id=run.id,
                attribute_key=key,
                value_type="numeric",
                value_numeric=value,
                quality_flag="ok",
                valid_from=_NOW,
            )

        pb.observation.bulk_upsert_current_observations([observation("a", 1.0)])
        digest_a = pb.observation.digest_current_values(
            attribute_key="a", feature_type_slug="sample_point"
        )
        pb.observation.bulk_upsert_current_observations([observation("b", 2.0)])
        assert (
            pb.observation.digest_current_values(
                attribute_key="a", feature_type_slug="sample_point"
            )
            == digest_a
        )
        pb.observation.bulk_upsert_current_observations([observation("a", 3.0)])
        assert (
            pb.observation.digest_current_values(
                attribute_key="a", feature_type_slug="sample_point"
            )
            != digest_a
        )
        # An identical re-upsert keeps the row, so its lineage digest holds, as
        # a feature's already does (test above).
        lineage_a = pb.observation.digest_current_observations(
            attribute_key="a", feature_type_slug="sample_point"
        )
        pb.observation.bulk_upsert_current_observations([observation("a", 3.0)])
        assert (
            pb.observation.digest_current_observations(
                attribute_key="a", feature_type_slug="sample_point"
            )
            == lineage_a
        )

        containment = RelationshipWrite(
            parent_feature_id=grid.id,
            child_feature_id=point.id,
            relationship_kind="spatial_containment",
            derived_from_ingestion_run_id=run.id,
            valid_from=_NOW,
        )
        pb.feature_relationship.bulk_upsert_current_relationships([containment])
        rel_digest = pb.feature_relationship.digest_current_relationship_lineage(
            relationship_kind="spatial_containment",
            child_type_slug="sample_point",
        )
        proximity = RelationshipWrite(
            parent_feature_id=grid.id,
            child_feature_id=point.id,
            relationship_kind="euclidean_proximity",
            relationship_metric="euclidean",
            distance_m=10.0,
            derived_from_ingestion_run_id=run.id,
            valid_from=_NOW,
        )
        pb.feature_relationship.bulk_upsert_current_relationships([proximity])
        assert (
            pb.feature_relationship.digest_current_relationship_lineage(
                relationship_kind="spatial_containment",
                child_type_slug="sample_point",
            )
            == rel_digest
        )
        # An identical re-upsert keeps the edge and its digest; a containment
        # edge that actually moves changes it.
        pb.feature_relationship.bulk_upsert_current_relationships([containment])
        assert (
            pb.feature_relationship.digest_current_relationship_lineage(
                relationship_kind="spatial_containment",
                child_type_slug="sample_point",
            )
            == rel_digest
        )
        [other_grid] = pb.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=grid.feature_type_id,
                    type_slug="grid_cell",
                    source_id=source.id,
                    ingestion_run_id=run.id,
                    geometry_wkb_hex=_POINT,
                    source_record_ref="other_grid",
                    valid_from=_NOW,
                )
            ]
        )
        pb.feature_relationship.bulk_upsert_current_relationships(
            [containment.model_copy(update={"parent_feature_id": other_grid.id})]
        )
        assert (
            pb.feature_relationship.digest_current_relationship_lineage(
                relationship_kind="spatial_containment",
                child_type_slug="sample_point",
            )
            != rel_digest
        )


@pytest.mark.contract
def test_retiring_what_depends_on_a_retired_feature_moves_its_generation(
    backend_kind: str, tmp_path: Path
) -> None:
    """Rows that stop being current are a change like any other. A region that is
    replaced retires the grid's containment edges, which belong to the GRID loader's
    relationship scope, and nothing moved that scope's generation: every digest of
    those edges stayed as it was, so a loader whose manifest recorded them was
    rehydrated over edges that no longer existed (the reporting scope read empty)."""
    from ghsci.storage.input_generation import observation_term, relationship_term

    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        grid, point, point_write, source, run = _seed(pb)
        ops = _GenerationOps(pb, backend_kind)
        pb.observation.bulk_upsert_current_observations(
            [
                ObservationWrite(
                    feature_id=point.id,
                    source_id=source.id,
                    ingestion_run_id=run.id,
                    attribute_key="a",
                    value_type="numeric",
                    value_numeric=1.0,
                    quality_flag="ok",
                    valid_from=_NOW,
                )
            ]
        )
        pb.feature_relationship.bulk_upsert_current_relationships(
            [
                RelationshipWrite(
                    parent_feature_id=grid.id,
                    child_feature_id=point.id,
                    relationship_kind="spatial_containment",
                    derived_from_ingestion_run_id=run.id,
                    valid_from=_NOW,
                )
            ]
        )
        rel_term = relationship_term("sample_point", "spatial_containment")
        obs_term = observation_term("sample_point", "a")
        rel_before, obs_before = ops.read(rel_term), ops.read(obs_term)
        rel_digest = pb.feature_relationship.digest_current_relationship_lineage(
            relationship_kind="spatial_containment", child_type_slug="sample_point"
        )

        # The PARENT is replaced (a changed re-apply retires it and mints a fresh id).
        pb.feature.bulk_insert_features(
            [
                FeatureWrite(
                    feature_type_id=grid.feature_type_id,
                    type_slug="grid_cell",
                    source_id=source.id,
                    ingestion_run_id=run.id,
                    geometry_wkb_hex=_POINT,
                    source_record_ref="grid",
                    attributes_json={"changed": True},
                    valid_from=_NOW,
                )
            ]
        )
        assert pb.feature_relationship.retire_current_for_retired_features() == 1
        assert ops.read(rel_term) != rel_before
        assert (
            pb.feature_relationship.digest_current_relationship_lineage(
                relationship_kind="spatial_containment",
                child_type_slug="sample_point",
            )
            != rel_digest
        )

        # The feature an observation is ON is replaced.
        pb.feature.bulk_insert_features(
            [point_write.model_copy(update={"attributes_json": {"changed": True}})]
        )
        assert pb.observation.retire_current_for_retired_features() == 1
        assert ops.read(obs_term) != obs_before

        # Nothing left to retire: a sweep that retires nothing moves nothing.
        settled = ops.read(obs_term), ops.read(rel_term)
        assert pb.observation.retire_current_for_retired_features() == 0
        assert pb.feature_relationship.retire_current_for_retired_features() == 0
        assert (ops.read(obs_term), ops.read(rel_term)) == settled


@pytest.mark.contract
def test_retiring_a_key_moves_its_generations_and_keeps_its_history(
    backend_kind: str, tmp_path: Path
) -> None:
    """A key whose loader left the plan goes from every feature type it sits on,
    with no row deleted, and the generations of what went move: a reuse key that
    read those rows sees them gone. Nothing else moves, and a second pass finds
    nothing to do."""
    from ghsci.storage.input_generation import observation_term

    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        grid, point, _, source, run = _seed(pb)
        ops = _GenerationOps(pb, backend_kind)

        def on(feature: Any, attribute_key: str) -> ObservationWrite:
            return ObservationWrite(
                feature_id=feature.id,
                source_id=source.id,
                ingestion_run_id=run.id,
                attribute_key=attribute_key,
                value_type="numeric",
                value_numeric=1.0,
                quality_flag="ok",
                valid_from=_NOW,
            )

        pb.observation.bulk_upsert_current_observations(
            [on(grid, "a"), on(point, "a"), on(point, "b")]
        )
        retired = [
            observation_term("grid_cell", "a"),
            observation_term("sample_point", "a"),
        ]
        kept = observation_term("sample_point", "b")
        before = [ops.read(term) for term in retired], ops.read(kept)

        assert pb.observation.retire_current_observations_of_key("a") == 2

        probe = pb.observation.exists_current_observation
        assert not probe(attribute_key="a", feature_type_slug="grid_cell")
        assert not probe(attribute_key="a", feature_type_slug="sample_point")
        assert probe(attribute_key="b", feature_type_slug="sample_point")
        assert ops.observation_rows("a") == (2, 0)
        moved = [ops.read(term) for term in retired]
        assert all(m != b for m, b in zip(moved, before[0], strict=True))
        assert ops.read(kept) == before[1]

        # Nothing left of the key: nothing retires, nothing moves.
        assert pb.observation.retire_current_observations_of_key("a") == 0
        assert [ops.read(term) for term in retired] == moved


@pytest.mark.contract
def test_current_observation_scopes_of_a_source(
    backend_kind: str, tmp_path: Path
) -> None:
    """One ``(feature type, attribute key)`` per scope a source's current
    observations sit in, however many rows it holds: a retired key is gone, and
    another source holds none of them."""
    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        grid, point, _, source, run = _seed(pb)

        def on(feature: Any, attribute_key: str) -> ObservationWrite:
            return ObservationWrite(
                feature_id=feature.id,
                source_id=source.id,
                ingestion_run_id=run.id,
                attribute_key=attribute_key,
                value_type="numeric",
                value_numeric=1.0,
                quality_flag="ok",
                valid_from=_NOW,
            )

        scopes = pb.observation.list_current_observation_scopes
        assert scopes(source_id=source.id) == set()

        pb.observation.bulk_upsert_current_observations(
            [on(grid, "a"), on(point, "a"), on(point, "b")]
        )
        assert scopes(source_id=source.id) == {
            ("grid_cell", "a"),
            ("sample_point", "a"),
            ("sample_point", "b"),
        }
        assert scopes(source_id=DataSourceId(uuid4())) == set()

        pb.observation.retire_current_observations_of_key("b")
        assert ("sample_point", "b") not in scopes(source_id=source.id)


class _GenerationOps:
    """The raw plumbing these two tests need, per engine: read/bump a
    generation term, and run engine-dialect SQL. The invariants under test are
    portable; a raw connection and its placeholder style are not."""

    def __init__(self, pb: Any, backend_kind: str) -> None:
        self._pb = pb
        self._kind = backend_kind

    def read(self, term: Any) -> str | None:
        if self._kind == "duckdb":
            return read_generation(self._pb.indicator_result._con, term)
        from ghsci_server.storage_postgres.input_generation import (
            read_generation as pg_read,
        )

        with self._pb._connections.connection() as conn:
            return pg_read(conn, self._pb.project_id, term)

    def bump(self, terms: list[Any]) -> None:
        if self._kind == "duckdb":
            bump_generations(self._pb.indicator_result._con, terms)
            return
        from ghsci_server.storage_postgres.input_generation import (
            bump_generations as pg_bump,
        )

        with self._pb._connections.connection() as conn:
            pg_bump(conn, self._pb.project_id, terms)

    def observation_rows(self, attribute_key: str) -> tuple[int, int]:
        """How many rows of the key exist, and how many of them are current."""
        if self._kind == "duckdb":
            row = self._pb.indicator_result._con.execute(
                "SELECT count(*), count(*) FILTER (is_current) "
                "FROM curated.observation WHERE attribute_key = ?",
                [attribute_key],
            ).fetchone()
        else:
            with self._pb._connections.connection() as conn:
                row = conn.execute(
                    "SELECT count(*), count(*) FILTER (WHERE is_current) "
                    "FROM observation WHERE project_id = %s AND attribute_key = %s",
                    (self._pb.project_id, attribute_key),
                ).fetchone()
        return int(row[0]), int(row[1])

    def delete_generation_row(self, domain: str, scope_key: str) -> None:
        if self._kind == "duckdb":
            self._pb.indicator_result._con.execute(
                "DELETE FROM catalog.input_generation "
                "WHERE domain = ? AND scope_key = ?",
                [domain, scope_key],
            )
            return
        with self._pb._connections.connection() as conn:
            conn.execute(
                "DELETE FROM input_generation "
                "WHERE project_id = %s AND domain = %s AND scope_key = %s",
                (self._pb.project_id, domain, scope_key),
            )

    def rewrite_feature_lineage(self, feature_id: Any) -> None:
        """Mutate a current feature's ingestion_run_id WITHOUT bumping the
        generation — simulating a writer that predates the metadata table."""
        if self._kind == "duckdb":
            self._pb.indicator_result._con.execute(
                "UPDATE curated.feature SET ingestion_run_id = ? "
                "WHERE id = ? AND is_current = TRUE",
                [str(uuid4()), str(feature_id)],
            )
            return
        with self._pb._connections.connection() as conn:
            conn.execute(
                "UPDATE feature SET ingestion_run_id = %s "
                "WHERE project_id = %s AND id = %s AND is_current",
                (str(uuid4()), self._pb.project_id, str(feature_id)),
            )


@pytest.mark.contract
def test_generation_bump_rolls_back_with_canonical_transaction(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        _seed(pb)
        ops = _GenerationOps(pb, backend_kind)
        term = feature_term("sample_point")
        before = ops.read(term)
        assert before is not None

        with pytest.raises(RuntimeError, match="rollback sentinel"):
            with pb.unit_of_work():
                ops.bump([term])
                raise RuntimeError("rollback sentinel")

        assert ops.read(term) == before


@pytest.mark.contract
def test_missing_generation_falls_back_to_content_digest(
    backend_kind: str, tmp_path: Path
) -> None:
    """An absent metadata row must remain safe during upgrades/recovery."""
    with open_backend(backend_kind, tmp_path) as backend:
        pb = open_project(backend).backend
        _, point, _, _, _ = _seed(pb)
        ops = _GenerationOps(pb, backend_kind)
        ops.delete_generation_row("feature", "sample_point")

        before = pb.feature.digest_current_features(feature_type_slug="sample_point")
        assert not before.startswith("generation:")

        ops.rewrite_feature_lineage(point.id)
        after = pb.feature.digest_current_features(feature_type_slug="sample_point")
        assert after != before
