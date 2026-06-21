"""Resolve same-batch feature references after feature upsert.

Loaders author a ``CuratedWriteBatch`` as one logical unit: feature writes plus
dependent observations/relationships. ``FeatureWrite.id`` is therefore a
provisional intra-batch handle. The feature repository is still free to preserve
an existing row id, use the caller-provided id on first insert, or replace a
changed current feature with a fresh row id.

This module is the storage-layer identity map between those two worlds. It is
a backend-neutral SSOT (the duckdb adapter today, plus any future backend) so
every loader gets the same resolution semantics.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from ghsci.storage.ids import FeatureId
from ghsci.storage.interfaces.feature import FeatureRow, FeatureWrite
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite
from ghsci.storage.interfaces.observation import ObservationWrite


@dataclass(frozen=True)
class FeatureIdentity:
    """Logical feature identity, stable across row-version replacement."""

    feature_type_id: object
    source_id: object
    source_record_ref: str

    @classmethod
    def from_write(cls, write: FeatureWrite) -> FeatureIdentity:
        return cls(write.feature_type_id, write.source_id, write.source_record_ref)


@dataclass(frozen=True)
class CuratedBatchReferenceMap:
    """Mapping from loader-authored handles to actual persisted row ids."""

    by_provisional_id: dict[FeatureId, FeatureId]
    by_identity: dict[FeatureIdentity, FeatureId]

    def resolve_id(self, feature_id: FeatureId) -> FeatureId:
        return self.by_provisional_id.get(feature_id, feature_id)


def build_feature_reference_map(
    feature_writes: Sequence[FeatureWrite],
    applied_features: Sequence[FeatureRow],
) -> CuratedBatchReferenceMap:
    """Build the identity map from one feature upsert result.

    Repositories return one ``FeatureRow`` per ``FeatureWrite`` in input order.
    That row carries the actual current id after no-op / first-insert /
    retire-then-insert semantics have been applied.
    """
    if len(feature_writes) != len(applied_features):
        raise ValueError(
            "feature repository returned a different number of rows than writes: "
            f"{len(applied_features)} rows for {len(feature_writes)} writes"
        )

    by_provisional_id: dict[FeatureId, FeatureId] = {}
    by_identity: dict[FeatureIdentity, FeatureId] = {}
    for write, row in zip(feature_writes, applied_features, strict=True):
        actual_id = row.id
        by_identity[FeatureIdentity.from_write(write)] = actual_id
        if write.id is not None:
            by_provisional_id[write.id] = actual_id
    return CuratedBatchReferenceMap(
        by_provisional_id=by_provisional_id,
        by_identity=by_identity,
    )


def resolve_observation_writes(
    observations: Iterable[ObservationWrite],
    ref_map: CuratedBatchReferenceMap,
) -> list[ObservationWrite]:
    """Rewrite same-batch observation feature refs to actual current ids."""
    return [
        obs.model_copy(update={"feature_id": ref_map.resolve_id(obs.feature_id)})
        for obs in observations
    ]


def resolve_relationship_writes(
    relationships: Iterable[RelationshipWrite],
    ref_map: CuratedBatchReferenceMap,
) -> list[RelationshipWrite]:
    """Rewrite same-batch relationship endpoints to actual current ids."""
    resolved: list[RelationshipWrite] = []
    for rel in relationships:
        resolved.append(
            rel.model_copy(
                update={
                    "parent_feature_id": ref_map.resolve_id(rel.parent_feature_id),
                    "child_feature_id": ref_map.resolve_id(rel.child_feature_id),
                }
            )
        )
    return resolved


__all__ = [
    "CuratedBatchReferenceMap",
    "FeatureIdentity",
    "build_feature_reference_map",
    "resolve_observation_writes",
    "resolve_relationship_writes",
]
