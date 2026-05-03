"""``curated.feature_relationship`` + closure-table maintenance.

Three v1 kinds (``spatial_containment``, ``network_proximity``,
``euclidean_proximity``) per ``06_CANONICAL_DATA_MODEL.md``. Closure
maintenance is the trickiest single piece in v1 (per the M4 risk
note in the roadmap); this Protocol only declares the surface — the
M4 DuckDB adapter implements the maintenance algorithm.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal, Protocol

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
        """Atomic insert + retire-current + closure-maintenance.

        Enforces the per-kind partial-unique invariant from the
        architecture's "Rules per kind" table. For
        ``spatial_containment`` rows, maintains
        ``curated.feature_relationship_closure`` in the same
        transaction. Cycle attempts raise ``CycleDetectedError``.
        """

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
        """Transitive descendants via closure table; ``max_depth=None`` = unbounded."""

    def list_ancestors_of(
        self,
        descendant_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        max_depth: int | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        """Transitive ancestors via closure table."""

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
