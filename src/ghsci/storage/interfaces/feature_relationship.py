"""``curated.feature_relationship`` repository port.

Three v1 kinds (``spatial_containment``, ``network_proximity``,
``euclidean_proximity``) per ``06_CANONICAL_DATA_MODEL.md``. Transitive
containment descendants/ancestors are **recomputed on read** (recursive CTE in
the duckdb adapter / shared BFS in memory + scenarios) — there is no
materialized closure table (removed; see
``docs/ARCH_REMEDIATION_PLAN_2026-06-14.md`` P1-03').
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal, NamedTuple, Protocol

from pydantic import BaseModel, ConfigDict

from ghsci.storage.ids import (
    FeatureId,
    IngestionRunId,
    RelationshipId,
    ScenarioId,
)

# Closed v1 vocabulary, mirrored across the codebase (kept in sync
# with ghsci.catalog.enums.RELATIONSHIP_KINDS via a contract test).
RelationshipKind = Literal[
    "spatial_containment", "network_proximity", "euclidean_proximity"
]
RelationshipMetric = Literal["network_walking", "network_cycling", "euclidean"]


class RelationshipLineage(NamedTuple):
    """The only relationship fields the aggregation-pushdown path reads.

    ``(id, derived_from_ingestion_run_id)`` is what the indicator fingerprint
    hashes; the two endpoint ids are what the resolver's parent-validity filter
    and its child→parent grouping map need. Field names match ``RelationshipRow``,
    so this structurally satisfies the fingerprint's ``HasRelationshipLineage``
    Protocol and both consumers read the same attributes — same results, without
    parsing ``metadata_json`` and validating the unused columns per row.

    A NamedTuple rather than a model: nothing validates these, they are read
    straight out of DuckDB and hashed.
    """

    id: RelationshipId
    derived_from_ingestion_run_id: IngestionRunId
    parent_feature_id: FeatureId
    child_feature_id: FeatureId


class RelationshipRow(BaseModel):
    """One row from ``curated.feature_relationship``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: RelationshipId
    parent_feature_id: FeatureId
    child_feature_id: FeatureId
    relationship_kind: RelationshipKind
    relationship_metric: RelationshipMetric | None = None
    distance_m: float | None = None
    derived_from_ingestion_run_id: IngestionRunId
    scenario_id: ScenarioId | None = None
    is_removal: bool = False
    metadata_json: dict[str, Any] = {}
    valid_from: datetime
    valid_to: datetime | None = None
    is_current: bool
    created_at: datetime


class RelationshipWrite(BaseModel):
    """Input shape for ``bulk_upsert_current_relationships``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    parent_feature_id: FeatureId
    child_feature_id: FeatureId
    relationship_kind: RelationshipKind
    relationship_metric: RelationshipMetric | None = None
    distance_m: float | None = None
    derived_from_ingestion_run_id: IngestionRunId
    metadata_json: dict[str, Any] = {}
    valid_from: datetime


class FeatureRelationshipRepository(Protocol):
    """Bridge-table repository with closure maintenance for transitive kinds."""

    def bulk_upsert_current_relationships(
        self,
        relationships: Iterable[RelationshipWrite],
    ) -> list[RelationshipRow]:
        """Atomic insert + retire-current.

        Enforces the per-kind partial-unique invariant from the
        architecture's "Rules per kind" table (``spatial_containment`` is
        one-parent-per-child). Cycle attempts raise ``CycleDetectedError``
        (checked by walking the base containment edges).
        """

    def retire_current_for_retired_features(self) -> int:
        """Retire current relationships with retired endpoints; returns the
        number retired (0 == the zero-orphan invariant holds). Audit path —
        the columnar apply retires its own batch's dependents scoped. Retires
        rows whose parent/child feature was retired in the same curated write batch — the apply write path
        (``apply_curated_write_batch``) calls this between the feature write and
        the relationship write so orphaned edges don't outlive their endpoints.
        Idempotent."""
        ...

    def list_children_of(
        self,
        parent_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        """Direct (depth=1) children — single-level read."""

    def list_parent_of(
        self,
        child_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        scenario_id: ScenarioId | None = None,
    ) -> RelationshipRow | None:
        """Direct parent for one-parent kinds (containment)."""

    def list_descendants_of(
        self,
        ancestor_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        max_depth: int | None = None,
        descendant_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        """Transitive descendants (recomputed on read); ``max_depth=None`` = unbounded."""

    def list_descendant_ids_of(
        self,
        ancestor_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        descendant_type_slug: str | None = None,
        max_depth: int | None = None,
    ) -> set[FeatureId]:
        """The same closure as ``list_descendants_of``, as bare ids.

        For callers that want membership, not edges. ``descendant_type_slug``
        filters in the engine (unlike ``list_descendants_of``, which ignores
        it and leaves the filter to the caller), so the reporting-scope read
        does not have to materialize a row per node and then re-read every
        feature of the grain just to intersect ids.
        """

    def list_ancestors_of(
        self,
        descendant_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        max_depth: int | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        """Transitive ancestors (recomputed on read)."""

    def list_proximate(
        self,
        *,
        source_feature_id: FeatureId,
        relationship_kind: RelationshipKind,
        relationship_metric: RelationshipMetric,
        max_distance_m: float,
        target_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        """Distance-filtered proximity reads."""

    def list_relationship_lineage_by_kind(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
    ) -> list[RelationshipLineage]:
        """``list_relationships_by_kind`` narrowed to the two fingerprint fields.

        Same predicate and therefore the same row set — only the projection
        differs. Baseline only (no ``scenario_id``): the sole caller is the
        aggregation pushdown, which is itself gated on the baseline path.
        """

    def count_current_children_by_parent(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
        parent_type_slug: str,
    ) -> dict[FeatureId, int]:
        """Count baseline current direct children per current parent in SQL.

        Only parents with at least one matching child are returned. Callers that
        need explicit zeroes iterate their independently projected parent ids.
        """
        ...

    def list_relationships_by_kind(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        """Bulk-of-kind read; useful for catalog audit + sync.

        ``child_type_slug`` is required (per
        ``03_STORAGE_ABSTRACTION.md``).
        """


__all__ = [
    "FeatureRelationshipRepository",
    "RelationshipKind",
    "RelationshipMetric",
    "RelationshipRow",
    "RelationshipWrite",
]
