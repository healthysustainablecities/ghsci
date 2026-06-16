"""Pure, storage-agnostic validators for ``FeatureRelationship`` writes.

Single source of truth for the per-kind and self-loop invariants, shared by
the memory and duckdb adapters (they were byte-for-byte duplicated before).
These are pure functions over a :class:`RelationshipWrite` — no storage access
— so they live outside either adapter.

Cycle detection is intentionally **not** here: it reads adapter-specific state
(a SQL closure query in duckdb vs an in-memory walk in the memory backend) and
stays per-adapter as ``_reject_cycle``.
"""

from __future__ import annotations

from ghsci.storage.errors import CycleDetectedError, PreconditionFailedError
from ghsci.storage.interfaces.feature_relationship import RelationshipWrite


def validate_kind(write: RelationshipWrite) -> None:
    """Enforce the per-kind metric/distance shape: ``spatial_containment``
    carries neither; the proximity kinds require a ``relationship_metric``."""
    if write.relationship_kind == "spatial_containment":
        if write.relationship_metric is not None or write.distance_m is not None:
            raise PreconditionFailedError(
                "spatial_containment carries no metric/distance"
            )
    elif write.relationship_metric is None:
        raise PreconditionFailedError(
            f"{write.relationship_kind} requires relationship_metric"
        )


def reject_self_loop(write: RelationshipWrite) -> None:
    """Reject the trivial cycle (a feature related to itself)."""
    if write.parent_feature_id == write.child_feature_id:
        raise CycleDetectedError(
            "self-loop attempted",
            context={"feature_id": str(write.parent_feature_id)},
        )
