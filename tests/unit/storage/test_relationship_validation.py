"""Tier 2 — pure FeatureRelationship validators.

The single source of truth shared by the memory + duckdb adapters
(``src/ghsci/storage/_relationship_validation.py``), extracted from the
byte-identical per-adapter copies. Pure functions over a RelationshipWrite —
no storage needed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from ghsci.storage._relationship_validation import reject_self_loop, validate_kind
from ghsci.storage.errors import CycleDetectedError, PreconditionFailedError
from ghsci.storage.ids import FeatureId, IngestionRunId
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipMetric,
    RelationshipWrite,
)


def _write(
    *,
    parent: FeatureId | None = None,
    child: FeatureId | None = None,
    kind: RelationshipKind = "spatial_containment",
    metric: RelationshipMetric | None = None,
    distance_m: float | None = None,
) -> RelationshipWrite:
    return RelationshipWrite(
        parent_feature_id=parent or FeatureId(uuid4()),
        child_feature_id=child or FeatureId(uuid4()),
        relationship_kind=kind,
        relationship_metric=metric,
        distance_m=distance_m,
        derived_from_ingestion_run_id=IngestionRunId(uuid4()),
        valid_from=datetime.now(UTC),
    )


# ---- validate_kind ----


@pytest.mark.unit
def test_validate_kind_containment_without_metric_ok() -> None:
    validate_kind(_write(kind="spatial_containment"))  # no raise


@pytest.mark.unit
def test_validate_kind_containment_with_metric_rejected() -> None:
    with pytest.raises(PreconditionFailedError, match="no metric/distance"):
        validate_kind(_write(kind="spatial_containment", metric="euclidean"))


@pytest.mark.unit
def test_validate_kind_containment_with_distance_rejected() -> None:
    with pytest.raises(PreconditionFailedError, match="no metric/distance"):
        validate_kind(_write(kind="spatial_containment", distance_m=10.0))


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["network_proximity", "euclidean_proximity"])
def test_validate_kind_proximity_with_metric_ok(kind: RelationshipKind) -> None:
    validate_kind(_write(kind=kind, metric="euclidean", distance_m=5.0))  # no raise


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["network_proximity", "euclidean_proximity"])
def test_validate_kind_proximity_without_metric_rejected(
    kind: RelationshipKind,
) -> None:
    with pytest.raises(PreconditionFailedError, match="requires relationship_metric"):
        validate_kind(_write(kind=kind))


# ---- reject_self_loop ----


@pytest.mark.unit
def test_reject_self_loop_distinct_endpoints_ok() -> None:
    reject_self_loop(_write())  # parent != child by construction → no raise


@pytest.mark.unit
def test_reject_self_loop_same_endpoint_rejected() -> None:
    fid = FeatureId(uuid4())
    with pytest.raises(CycleDetectedError) as exc:
        reject_self_loop(_write(parent=fid, child=fid))
    assert exc.value.context == {"feature_id": str(fid)}
