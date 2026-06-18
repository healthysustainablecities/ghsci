"""In-memory ``FeatureRelationshipRepository``.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md``:

* Three kinds: ``spatial_containment`` (transitive — descendants/ancestors
  recomputed on read), ``network_proximity``, ``euclidean_proximity`` (both
  non-transitive).
* Per-kind partial-unique invariant on ``is_current = true``:
  - containment: ``(child_feature_id, kind, scenario_id)``
  - proximity: ``(parent, child, kind, metric, scenario_id)``
* ``bulk_upsert_current_relationships`` is the only legal write path;
  it retires-old + inserts-new (one-parent-per-child for containment) and
  rejects cycles by walking the base edges.
* Transitive reads (``list_descendants_of`` / ``list_ancestors_of``) and
  scenario overlays both recompute on read via
  ``ghsci.storage._closure_read.bfs_closure`` /
  ``ghsci.storage.scenario_overlay`` — there is no materialized closure table
  (removed; see ``docs/ARCH_REMEDIATION_PLAN_2026-06-14.md`` P1-03').
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.storage._closure_read import assert_acyclic_containment, bfs_closure
from ghsci.storage._fk import inactive_feature_ids_error, unknown_feature_ids_error
from ghsci.storage._relationship_validation import reject_self_loop, validate_kind
from ghsci.storage.ids import (
    FeatureId,
    RelationshipId,
    ScenarioId,
)
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipMetric,
    RelationshipRow,
    RelationshipWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.scenario_overlay import (
    apply_relationship_overlay,
    compute_scenario_closure,
)

_TRANSITIVE_KINDS: frozenset[RelationshipKind] = frozenset({"spatial_containment"})


def _is_transitive(kind: RelationshipKind) -> bool:
    return kind in _TRANSITIVE_KINDS


@dataclass
class InMemoryFeatureRelationshipRepository:
    _rows: dict[RelationshipId, RelationshipRow] = field(default_factory=dict)
    _scenarios: ScenarioRepository | None = None
    # Wired by MemoryProjectBackend so the FK-validation path can
    # query curated.feature without an SQL backend (parity with the
    # DuckDB adapter, which queries the table directly).
    _features: Any = None  # InMemoryFeatureRepository

    def _bind_scenarios(self, scenarios: ScenarioRepository) -> None:
        self._scenarios = scenarios

    def _bind_features(self, features: Any) -> None:
        self._features = features

    def _baseline_current_of_kind(
        self, relationship_kind: RelationshipKind
    ) -> list[RelationshipRow]:
        return [
            r
            for r in self._rows.values()
            if r.is_current
            and r.relationship_kind == relationship_kind
            and r.scenario_id is None
        ]

    # ---- Write path -------------------------------------------------

    def bulk_upsert_current_relationships(
        self, relationships: Iterable[RelationshipWrite]
    ) -> list[RelationshipRow]:
        writes = list(relationships)
        # App-layer FK validation: parent/child feature_ids must
        # exist in the feature repo. Parity with DuckDB adapter
        # (where the SQL FK was dropped per migration 0003).
        if self._features is not None:
            distinct: set[FeatureId] = set()
            for w in writes:
                distinct.add(w.parent_feature_id)
                distinct.add(w.child_feature_id)
            missing = distinct - self._features.existing_ids(distinct)
            if missing:
                raise unknown_feature_ids_error("feature_relationship", missing)
            inactive = distinct - self._features.current_ids(distinct)
            if inactive:
                raise inactive_feature_ids_error("feature_relationship", inactive)

        inserted: list[RelationshipRow] = []
        now = datetime.now(UTC)

        for write in writes:
            validate_kind(write)
            reject_self_loop(write)
            if _is_transitive(write.relationship_kind):
                self._reject_cycle(write)

            self._retire_existing_current(write, now=now)
            new_row = self._insert_relationship(write, now=now)
            inserted.append(new_row)

        # Endpoint-validity sweep (parity with the DuckDB adapter): retire any
        # current relationship of a kind in this batch whose endpoint feature is
        # no longer current. Covers the "orphaning re-apply" case where a loader
        # emits a different child set: the prior set's features are retired by
        # bulk_insert_features but their relationships would otherwise linger.
        # Just-inserted rows have validated-current endpoints, so they are never
        # swept. (Transitive reads recompute over the surviving base edges, so
        # there is no closure to sweep.)
        if self._features is not None and writes:
            feats = self._features._rows  # noqa: SLF001

            def _live(fid: FeatureId) -> bool:
                f = feats.get(fid)
                return f is not None and bool(f.is_current)

            batch_kinds = {w.relationship_kind for w in writes}
            for row_id, row in list(self._rows.items()):
                if (
                    row.is_current
                    and row.scenario_id is None
                    and row.relationship_kind in batch_kinds
                    and not (
                        _live(row.parent_feature_id) and _live(row.child_feature_id)
                    )
                ):
                    self._rows[row_id] = row.model_copy(
                        update={"valid_to": now, "is_current": False}
                    )

        return inserted

    def retire_current_for_retired_features(self) -> None:
        """Retire current baseline relationships with retired endpoints."""
        if self._features is None:
            return
        now = datetime.now(UTC)
        feats = self._features._rows  # noqa: SLF001

        def _live(fid: FeatureId) -> bool:
            f = feats.get(fid)
            return f is not None and bool(f.is_current)

        for row_id, row in list(self._rows.items()):
            if (
                row.is_current
                and row.scenario_id is None
                and not (_live(row.parent_feature_id) and _live(row.child_feature_id))
            ):
                self._rows[row_id] = row.model_copy(
                    update={"valid_to": now, "is_current": False}
                )

    # ---- Single-level reads ----------------------------------------

    def list_children_of(
        self,
        parent_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        del child_type_slug
        if scenario_id is None:
            return [
                r
                for r in self._rows.values()
                if r.is_current
                and r.parent_feature_id == parent_feature_id
                and r.relationship_kind == relationship_kind
                and r.scenario_id is None
            ]
        assert self._scenarios is not None, "scenario repo not bound"
        effective = apply_relationship_overlay(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
        )
        return [r for r in effective if r.parent_feature_id == parent_feature_id]

    def list_parent_of(
        self,
        child_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        scenario_id: ScenarioId | None = None,
    ) -> RelationshipRow | None:
        if scenario_id is None:
            for row in self._rows.values():
                if (
                    row.is_current
                    and row.child_feature_id == child_feature_id
                    and row.relationship_kind == relationship_kind
                    and row.scenario_id is None
                ):
                    return row
            return None
        assert self._scenarios is not None, "scenario repo not bound"
        effective = apply_relationship_overlay(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
        )
        for r in effective:
            if r.child_feature_id == child_feature_id:
                return r
        return None

    # ---- Transitive (closure-backed) reads -------------------------

    def list_descendants_of(
        self,
        ancestor_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        max_depth: int | None = None,
        descendant_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        del descendant_type_slug

        if not _is_transitive(relationship_kind):
            return []

        if scenario_id is None:
            return bfs_closure(
                self._baseline_current_of_kind(relationship_kind),
                source=ancestor_feature_id,
                direction="descendants",
                relationship_kind=relationship_kind,
                max_depth=max_depth,
            )

        assert self._scenarios is not None, "scenario repo not bound"
        return compute_scenario_closure(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
            source_feature_id=ancestor_feature_id,
            direction="descendants",
            max_depth=max_depth,
        )

    def list_ancestors_of(
        self,
        descendant_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        max_depth: int | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        if not _is_transitive(relationship_kind):
            return []

        if scenario_id is None:
            return bfs_closure(
                self._baseline_current_of_kind(relationship_kind),
                source=descendant_feature_id,
                direction="ancestors",
                relationship_kind=relationship_kind,
                max_depth=max_depth,
            )

        assert self._scenarios is not None, "scenario repo not bound"
        return compute_scenario_closure(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
            source_feature_id=descendant_feature_id,
            direction="ancestors",
            max_depth=max_depth,
        )

    # ---- Proximity reads --------------------------------------------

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
        del target_type_slug
        if scenario_id is None:
            return [
                r
                for r in self._rows.values()
                if r.is_current
                and r.parent_feature_id == source_feature_id
                and r.relationship_kind == relationship_kind
                and r.relationship_metric == relationship_metric
                and r.distance_m is not None
                and r.distance_m <= max_distance_m
                and r.scenario_id is None
            ]
        assert self._scenarios is not None, "scenario repo not bound"
        effective = apply_relationship_overlay(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
        )
        return [
            r
            for r in effective
            if r.parent_feature_id == source_feature_id
            and r.relationship_metric == relationship_metric
            and r.distance_m is not None
            and r.distance_m <= max_distance_m
        ]

    def list_relationships_by_kind(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        if scenario_id is None:
            # Gate BOTH endpoints on feature.is_current and honour
            # child_type_slug (parity with the DuckDB join). A relationship
            # row stays current while a parent/child feature is retired by
            # an orphaning re-apply; those dangling rows must not leak to
            # the indicator grouping. The child-type filter disambiguates a
            # kind shared by multiple loaders. When the feature repo isn't
            # bound (rare test setup) fall back to the relationship-only
            # filter, matching list_current_observations' memory gating.
            feats = self._features._rows if self._features is not None else None  # noqa: SLF001
            result: list[RelationshipRow] = []
            for r in self._rows.values():
                if not (
                    r.is_current
                    and r.relationship_kind == relationship_kind
                    and r.scenario_id is None
                ):
                    continue
                if feats is not None:
                    parent = feats.get(r.parent_feature_id)
                    child = feats.get(r.child_feature_id)
                    if parent is None or not parent.is_current:
                        continue
                    if child is None or not child.is_current:
                        continue
                    # Empty child_type_slug = "don't filter by child type"
                    # (aggregate_by_parent filters by PARENT type instead);
                    # the is_current gating above always applies.
                    if child_type_slug and child.type_slug != child_type_slug:
                        continue
                result.append(r)
            return result
        assert self._scenarios is not None, "scenario repo not bound"
        return apply_relationship_overlay(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
        )

    # ---- Internal write helpers ------------------------------------

    def _reject_cycle(self, write: RelationshipWrite) -> None:
        """A cycle would be created iff the new child is already an ancestor of
        the new parent. Walk up the base containment parent chain from the
        parent (the dict reflects edges inserted earlier in this batch too, so
        intra-batch chains are covered)."""
        parent_of = {
            r.child_feature_id: r.parent_feature_id
            for r in self._rows.values()
            if r.is_current
            and r.scenario_id is None
            and r.relationship_kind == write.relationship_kind
        }
        assert_acyclic_containment(
            parent_of,
            write.parent_feature_id,
            write.child_feature_id,
            context={
                "parent": str(write.parent_feature_id),
                "child": str(write.child_feature_id),
            },
        )

    def _retire_existing_current(
        self, write: RelationshipWrite, *, now: datetime
    ) -> None:
        """Per-kind partial-unique invariant: retire any current row
        whose identity matches the incoming write."""

        for row_id, row in list(self._rows.items()):
            if not row.is_current:
                continue
            if row.relationship_kind != write.relationship_kind:
                continue
            if row.scenario_id is not None:  # baseline-only in slice 5
                continue

            identity_match = False
            if row.relationship_kind == "spatial_containment":
                identity_match = row.child_feature_id == write.child_feature_id
            else:
                identity_match = (
                    row.parent_feature_id == write.parent_feature_id
                    and row.child_feature_id == write.child_feature_id
                    and row.relationship_metric == write.relationship_metric
                )

            if identity_match:
                self._rows[row_id] = row.model_copy(
                    update={"valid_to": now, "is_current": False}
                )

    def _insert_relationship(
        self, write: RelationshipWrite, *, now: datetime
    ) -> RelationshipRow:
        new_row = RelationshipRow(
            id=RelationshipId(uuid4()),
            parent_feature_id=write.parent_feature_id,
            child_feature_id=write.child_feature_id,
            relationship_kind=write.relationship_kind,
            relationship_metric=write.relationship_metric,
            distance_m=write.distance_m,
            derived_from_ingestion_run_id=write.derived_from_ingestion_run_id,
            scenario_id=None,
            is_removal=False,
            metadata_json=dict(write.metadata_json or {}),
            valid_from=write.valid_from,
            valid_to=None,
            is_current=True,
            created_at=now,
        )
        self._rows[new_row.id] = new_row
        return new_row


__all__ = ["InMemoryFeatureRelationshipRepository"]
