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
from ghsci.storage.ids import ConfigSnapshotId, ProjectId, RunId
from ghsci.storage.interfaces.feature import FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite
from tests._support.backends import open_backend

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
        pb = backend.open_project_backend(ProjectId(uuid4()))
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
        pb = backend.open_project_backend(ProjectId(uuid4()))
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
        pb.feature_relationship.bulk_upsert_current_relationships([containment])
        assert (
            pb.feature_relationship.digest_current_relationship_lineage(
                relationship_kind="spatial_containment",
                child_type_slug="sample_point",
            )
            != rel_digest
        )


@pytest.mark.contract
def test_generation_bump_rolls_back_with_canonical_transaction(
    backend_kind: str, tmp_path: Path
) -> None:
    with open_backend(backend_kind, tmp_path) as backend:
        pb = backend.open_project_backend(ProjectId(uuid4()))
        _seed(pb)
        con = pb.indicator_result._con
        term = feature_term("sample_point")
        before = read_generation(con, term)
        assert before is not None

        with pytest.raises(RuntimeError, match="rollback sentinel"):
            with pb.unit_of_work():
                bump_generations(con, [term])
                raise RuntimeError("rollback sentinel")

        assert read_generation(con, term) == before


@pytest.mark.contract
def test_missing_generation_falls_back_to_content_digest(
    backend_kind: str, tmp_path: Path
) -> None:
    """An absent metadata row must remain safe during upgrades/recovery."""
    with open_backend(backend_kind, tmp_path) as backend:
        pb = backend.open_project_backend(ProjectId(uuid4()))
        _, point, _, _, _ = _seed(pb)
        con = pb.indicator_result._con
        con.execute(
            "DELETE FROM catalog.input_generation "
            "WHERE domain = 'feature' AND scope_key = 'sample_point'"
        )

        before = pb.feature.digest_current_features(feature_type_slug="sample_point")
        assert not before.startswith("generation:")

        con.execute(
            "UPDATE curated.feature SET ingestion_run_id = ? "
            "WHERE id = ? AND is_current = TRUE",
            [str(uuid4()), str(point.id)],
        )
        after = pb.feature.digest_current_features(feature_type_slug="sample_point")
        assert after != before
