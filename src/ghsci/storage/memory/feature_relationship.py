"""In-memory ``FeatureRelationshipRepository`` with closure maintenance.

Per ``docs/architecture/06_CANONICAL_DATA_MODEL.md``:

* Three kinds: ``spatial_containment`` (transitive, closure
  maintained), ``network_proximity``, ``euclidean_proximity`` (both
  non-transitive — no closure rows generated).
* Per-kind partial-unique invariant on ``is_current = true``:
  - containment: ``(child_feature_id, kind, scenario_id)``
  - proximity: ``(parent, child, kind, metric, scenario_id)``
* ``bulk_upsert_current_relationships`` is the only legal write path;
  it retires-old + inserts-new + maintains the closure in one
  logical transaction.
* Scenario overlay reads (``relationship_add`` / ``relationship_remove``
  deltas + closure under scenario chain) compose with the canonical
  graph via ``ghsci.storage.scenario_overlay``.

Closure maintenance algorithm (per the architecture doc, "Maintenance
algorithm" under ``feature_relationship_closure``):

On insert of base row ``(A, B)``:
  1. add ``(A, B, depth=1, path=[A, B])``
  2. for each existing closure row ``(X, A, d_x, path_x)``,
     add ``(X, B, d_x + 1, path_x + [B])``
  3. for each existing closure row ``(B, Y, d_y, path_y)``,
     add ``(A, Y, d_y + 1, [A] + path_y)``
  4. for each pair ``(X, A)`` ancestor of A and ``(B, Y)`` descendant
     of B, add ``(X, Y, d_x + 1 + d_y, path_x + path_y)`` — the two
     endpoints of the just-inserted ``(A, B)`` edge stay adjacent in
     the path so retirement can match on them.

On retirement of base row ``(A, B)``: every closure row whose
``path`` contains ``A`` immediately followed by ``B`` is retired.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from ghsci.storage.errors import CycleDetectedError, PreconditionFailedError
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


@dataclass
class _ClosureEntry:
    """Internal closure-row mirror; the public surface returns
    ``RelationshipRow`` so the repository's read methods translate
    closure entries back into relationship-shaped rows when serving
    transitive descendants/ancestors."""

    id: UUID
    ancestor_feature_id: FeatureId
    descendant_feature_id: FeatureId
    relationship_kind: RelationshipKind
    depth: int
    path: list[FeatureId]
    scenario_id: ScenarioId | None
    is_removal: bool
    valid_from: datetime
    valid_to: datetime | None
    is_current: bool
    created_at: datetime


_TRANSITIVE_KINDS: frozenset[RelationshipKind] = frozenset({"spatial_containment"})


def _is_transitive(kind: RelationshipKind) -> bool:
    return kind in _TRANSITIVE_KINDS


@dataclass
class InMemoryFeatureRelationshipRepository:
    _rows: dict[RelationshipId, RelationshipRow] = field(default_factory=dict)
    _closure: dict[UUID, _ClosureEntry] = field(default_factory=dict)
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
            from ghsci.storage.errors import NotFoundError

            distinct: set[FeatureId] = set()
            for w in writes:
                distinct.add(w.parent_feature_id)
                distinct.add(w.child_feature_id)
            existing = {fid for fid in distinct if fid in self._features._rows}  # noqa: SLF001
            missing = distinct - existing
            if missing:
                raise NotFoundError(
                    f"feature_relationship references {len(missing)} unknown "
                    f"feature_id(s); first: {next(iter(missing))!r}",
                )

        inserted: list[RelationshipRow] = []
        now = datetime.now(UTC)

        for write in writes:
            self._validate_kind(write)
            self._reject_self_loop(write)
            if _is_transitive(write.relationship_kind):
                self._reject_cycle(write)

            self._retire_existing_current(write, now=now)
            new_row = self._insert_relationship(write, now=now)
            inserted.append(new_row)

            if _is_transitive(write.relationship_kind):
                self._maintain_closure_on_insert(
                    parent=new_row.parent_feature_id,
                    child=new_row.child_feature_id,
                    kind=new_row.relationship_kind,
                    scenario_id=new_row.scenario_id,
                    now=now,
                )

        return inserted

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
            return self._render_closure(
                relationship_kind=relationship_kind,
                ancestor_id=ancestor_feature_id,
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
            return self._render_closure(
                relationship_kind=relationship_kind,
                descendant_id=descendant_feature_id,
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
        del child_type_slug
        if scenario_id is None:
            return [
                r
                for r in self._rows.values()
                if r.is_current
                and r.relationship_kind == relationship_kind
                and r.scenario_id is None
            ]
        assert self._scenarios is not None, "scenario repo not bound"
        return apply_relationship_overlay(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
        )

    # ---- Internal write helpers ------------------------------------

    def _validate_kind(self, write: RelationshipWrite) -> None:
        if write.relationship_kind == "spatial_containment":
            if write.relationship_metric is not None or write.distance_m is not None:
                raise PreconditionFailedError(
                    "spatial_containment carries no metric/distance"
                )
        else:
            if write.relationship_metric is None:
                raise PreconditionFailedError(
                    f"{write.relationship_kind} requires relationship_metric"
                )

    def _reject_self_loop(self, write: RelationshipWrite) -> None:
        if write.parent_feature_id == write.child_feature_id:
            raise CycleDetectedError(
                "self-loop attempted",
                context={"feature_id": str(write.parent_feature_id)},
            )

    def _reject_cycle(self, write: RelationshipWrite) -> None:
        """A cycle exists if the new parent is already a descendant of
        the new child (transitive containment)."""

        # Walk the closure: is parent reachable from child?
        for entry in self._closure.values():
            if (
                entry.is_current
                and entry.scenario_id is None
                and entry.relationship_kind == write.relationship_kind
                and entry.ancestor_feature_id == write.child_feature_id
                and entry.descendant_feature_id == write.parent_feature_id
            ):
                raise CycleDetectedError(
                    "containment cycle would be created",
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
                if _is_transitive(row.relationship_kind):
                    self._retire_closure_for_edge(
                        parent=row.parent_feature_id,
                        child=row.child_feature_id,
                        kind=row.relationship_kind,
                        scenario_id=row.scenario_id,
                        now=now,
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

    # ---- Closure maintenance ---------------------------------------

    def _add_closure_entry(
        self,
        *,
        ancestor: FeatureId,
        descendant: FeatureId,
        kind: RelationshipKind,
        depth: int,
        path: list[FeatureId],
        scenario_id: ScenarioId | None,
        now: datetime,
    ) -> None:
        # Per-pair uniqueness for current rows in same scenario+kind.
        for entry_id, entry in list(self._closure.items()):
            if (
                entry.is_current
                and entry.relationship_kind == kind
                and entry.ancestor_feature_id == ancestor
                and entry.descendant_feature_id == descendant
                and entry.scenario_id == scenario_id
            ):
                # Replace — retire old.
                self._closure[entry_id] = _ClosureEntry(
                    **{**entry.__dict__, "valid_to": now, "is_current": False}
                )

        new_entry = _ClosureEntry(
            id=uuid4(),
            ancestor_feature_id=ancestor,
            descendant_feature_id=descendant,
            relationship_kind=kind,
            depth=depth,
            path=list(path),
            scenario_id=scenario_id,
            is_removal=False,
            valid_from=now,
            valid_to=None,
            is_current=True,
            created_at=now,
        )
        self._closure[new_entry.id] = new_entry

    def _maintain_closure_on_insert(
        self,
        *,
        parent: FeatureId,
        child: FeatureId,
        kind: RelationshipKind,
        scenario_id: ScenarioId | None,
        now: datetime,
    ) -> None:
        """Per the architecture's "Maintenance algorithm" — four cases."""

        # Case 1: direct edge.
        self._add_closure_entry(
            ancestor=parent,
            descendant=child,
            kind=kind,
            depth=1,
            path=[parent, child],
            scenario_id=scenario_id,
            now=now,
        )

        # Snapshot existing current rows for this (kind, scenario).
        relevant = [
            e
            for e in self._closure.values()
            if e.is_current
            and e.relationship_kind == kind
            and e.scenario_id == scenario_id
            and (e.ancestor_feature_id, e.descendant_feature_id) != (parent, child)
        ]

        # Case 2: ancestors of ``parent`` reach ``child``.
        ancestors_of_parent = [e for e in relevant if e.descendant_feature_id == parent]
        for x_to_a in ancestors_of_parent:
            self._add_closure_entry(
                ancestor=x_to_a.ancestor_feature_id,
                descendant=child,
                kind=kind,
                depth=x_to_a.depth + 1,
                path=[*x_to_a.path, child],
                scenario_id=scenario_id,
                now=now,
            )

        # Case 3: ``parent`` reaches descendants of ``child``.
        descendants_of_child = [e for e in relevant if e.ancestor_feature_id == child]
        for b_to_y in descendants_of_child:
            self._add_closure_entry(
                ancestor=parent,
                descendant=b_to_y.descendant_feature_id,
                kind=kind,
                depth=b_to_y.depth + 1,
                path=[parent, *b_to_y.path],
                scenario_id=scenario_id,
                now=now,
            )

        # Case 4: cross-product (X→...→A) × (B→...→Y). The new path
        # is x_to_a.path (ending with A=parent) + b_to_y.path
        # (starting with B=child) — both endpoints of the inserted
        # (parent, child) edge must appear adjacent in the path so
        # _retire_closure_for_edge can match them on retirement.
        for x_to_a in ancestors_of_parent:
            for b_to_y in descendants_of_child:
                self._add_closure_entry(
                    ancestor=x_to_a.ancestor_feature_id,
                    descendant=b_to_y.descendant_feature_id,
                    kind=kind,
                    depth=x_to_a.depth + 1 + b_to_y.depth,
                    path=[*x_to_a.path, *b_to_y.path],
                    scenario_id=scenario_id,
                    now=now,
                )

    def _retire_closure_for_edge(
        self,
        *,
        parent: FeatureId,
        child: FeatureId,
        kind: RelationshipKind,
        scenario_id: ScenarioId | None,
        now: datetime,
    ) -> None:
        """Retire every closure row whose path contains ``parent``
        immediately followed by ``child``."""

        for entry_id, entry in list(self._closure.items()):
            if not entry.is_current:
                continue
            if entry.relationship_kind != kind:
                continue
            if entry.scenario_id != scenario_id:
                continue
            if not _path_contains_edge(entry.path, parent, child):
                continue
            self._closure[entry_id] = _ClosureEntry(
                **{**entry.__dict__, "valid_to": now, "is_current": False}
            )

    # ---- Closure → relationship row rendering ----------------------

    def _render_closure(
        self,
        *,
        relationship_kind: RelationshipKind,
        ancestor_id: FeatureId | None = None,
        descendant_id: FeatureId | None = None,
        max_depth: int | None = None,
    ) -> list[RelationshipRow]:
        """Return synthesized RelationshipRows from current closure
        entries (depth ≥ 1; baseline only)."""

        out: list[RelationshipRow] = []
        for entry in self._closure.values():
            if not entry.is_current:
                continue
            if entry.relationship_kind != relationship_kind:
                continue
            if entry.scenario_id is not None:
                continue
            if ancestor_id is not None and entry.ancestor_feature_id != ancestor_id:
                continue
            if (
                descendant_id is not None
                and entry.descendant_feature_id != descendant_id
            ):
                continue
            if max_depth is not None and entry.depth > max_depth:
                continue
            out.append(_closure_to_row(entry))
        out.sort(key=lambda r: (r.created_at, str(r.id)))
        return out


def _path_contains_edge(
    path: list[FeatureId], parent: FeatureId, child: FeatureId
) -> bool:
    for i in range(len(path) - 1):
        if path[i] == parent and path[i + 1] == child:
            return True
    return False


def _closure_to_row(entry: _ClosureEntry) -> RelationshipRow:
    """Render a closure entry as a RelationshipRow for the read API.

    The synthesized row reports the ancestor as parent_feature_id and
    the descendant as child_feature_id; depth lives in metadata_json
    (the read API surface doesn't expose ``depth`` natively in v1).
    """

    return RelationshipRow(
        id=RelationshipId(entry.id),
        parent_feature_id=entry.ancestor_feature_id,
        child_feature_id=entry.descendant_feature_id,
        relationship_kind=entry.relationship_kind,
        relationship_metric=None,
        distance_m=None,
        derived_from_ingestion_run_id=_ZERO_RUN_ID,
        scenario_id=entry.scenario_id,
        is_removal=entry.is_removal,
        metadata_json={
            "closure_depth": entry.depth,
            "closure_path": [str(p) for p in entry.path],
        },
        valid_from=entry.valid_from,
        valid_to=entry.valid_to,
        is_current=entry.is_current,
        created_at=entry.created_at,
    )


# Used as a sentinel ``derived_from_ingestion_run_id`` on synthesized
# closure-row reads (the closure isn't directly produced by an
# ingestion run; the ancestry of the row is captured in the path).
from ghsci.storage.ids import IngestionRunId  # noqa: E402

_ZERO_RUN_ID = IngestionRunId(UUID("00000000-0000-0000-0000-000000000000"))


__all__ = ["InMemoryFeatureRelationshipRepository"]
