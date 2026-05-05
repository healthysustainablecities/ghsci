"""DuckDB-backed ``FeatureRelationshipRepository`` with closure maintenance.

Mirrors ``InMemoryFeatureRelationshipRepository`` against DuckDB SQL.
The closure-maintenance algorithm is the architecture doc's four-case
update; ``bulk_upsert_current_relationships`` wraps the whole
validate-retire-insert-closure loop in
``ghsci.storage.duckdb.transactions.atomic()`` so a failure on item N
rolls back items 0..N-1 (base rows + closure rows) together.

Per-kind partial-unique invariants enforced at the repository layer
(DuckDB v1.5 has no partial unique indexes).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import duckdb

from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.errors import CycleDetectedError, PreconditionFailedError
from ghsci.storage.ids import (
    FeatureId,
    IngestionRunId,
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

_REL_COLUMNS = (
    "id, parent_feature_id, child_feature_id, relationship_kind, "
    "relationship_metric, distance_m, derived_from_ingestion_run_id, "
    "scenario_id, is_removal, metadata_json, "
    "valid_from, valid_to, is_current, created_at"
)


def _aware(dt: Any) -> Any:
    """Attach UTC tz to a DuckDB-returned naive datetime so the row
    sorts consistently with in-memory backend rows (tz-aware UTC)."""
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


def _row_from_tuple(row: tuple[Any, ...]) -> RelationshipRow:
    return RelationshipRow(
        id=RelationshipId(row[0]),
        parent_feature_id=FeatureId(row[1]),
        child_feature_id=FeatureId(row[2]),
        relationship_kind=row[3],
        relationship_metric=row[4],
        distance_m=row[5],
        derived_from_ingestion_run_id=IngestionRunId(row[6]),
        scenario_id=ScenarioId(row[7]) if row[7] is not None else None,
        is_removal=row[8],
        metadata_json=(
            json.loads(row[9]) if isinstance(row[9], str) else (row[9] or {})
        ),
        valid_from=_aware(row[10]),
        valid_to=_aware(row[11]),
        is_current=row[12],
        created_at=_aware(row[13]),
    )


def _closure_to_row(
    closure_id: UUID,
    ancestor: UUID,
    descendant: UUID,
    kind: RelationshipKind,
    depth: int,
    path_json: str,
    scenario_id: UUID | None,
    is_removal: bool,
    valid_from: datetime,
    valid_to: datetime | None,
    is_current: bool,
    created_at: datetime,
) -> RelationshipRow:
    return RelationshipRow(
        id=RelationshipId(closure_id),
        parent_feature_id=FeatureId(ancestor),
        child_feature_id=FeatureId(descendant),
        relationship_kind=kind,
        relationship_metric=None,
        distance_m=None,
        derived_from_ingestion_run_id=_ZERO_RUN_ID,
        scenario_id=ScenarioId(scenario_id) if scenario_id is not None else None,
        is_removal=is_removal,
        metadata_json={
            "closure_depth": depth,
            "closure_path": json.loads(path_json),
        },
        valid_from=_aware(valid_from),
        valid_to=_aware(valid_to),
        is_current=is_current,
        created_at=_aware(created_at),
    )


_ZERO_RUN_ID = IngestionRunId(UUID("00000000-0000-0000-0000-000000000000"))


def _is_transitive(kind: RelationshipKind) -> bool:
    return kind in _TRANSITIVE_KINDS


class DuckdbFeatureRelationshipRepository:
    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        scenarios: ScenarioRepository | None = None,
    ) -> None:
        self._con = connection
        self._scenarios: ScenarioRepository | None = scenarios

    def _baseline_current_of_kind(
        self, relationship_kind: RelationshipKind
    ) -> list[RelationshipRow]:
        rows = self._con.execute(
            f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ?",
            [relationship_kind],
        ).fetchall()
        return [_row_from_tuple(r) for r in rows]

    # ---- Write path -------------------------------------------------

    def bulk_upsert_current_relationships(
        self, relationships: Iterable[RelationshipWrite]
    ) -> list[RelationshipRow]:
        writes = list(relationships)
        if not writes:
            return []

        inserted_ids: list[str] = []
        now = datetime.now(UTC)

        # Validation that doesn't touch state runs up front so we
        # don't pay rollback cost on a malformed input. Cycle checks
        # depend on prior mutations in the same batch and therefore
        # run inside the transaction.
        for write in writes:
            self._validate_kind(write)
            self._reject_self_loop(write)

        # App-layer FK validation: parent/child feature_ids must
        # exist in curated.feature. The SQL FK was dropped (DuckDB
        # v1.x UPDATE-on-FK-referenced-parent blocker; see migration
        # 0003). Enforced here instead, mirroring the same pattern
        # used by IndicatorResultRepository.write_indicator_results.
        with atomic(self._con):
            self._validate_feature_ids_exist(writes)
            for write in writes:
                if _is_transitive(write.relationship_kind):
                    self._reject_cycle(write)
                    self._retire_existing_containment(write, now=now)
                else:
                    self._retire_existing_proximity(write, now=now)

                new_id = self._insert_relationship(write, now=now)
                inserted_ids.append(str(new_id))

                if _is_transitive(write.relationship_kind):
                    self._maintain_closure_on_insert(
                        parent=write.parent_feature_id,
                        child=write.child_feature_id,
                        kind=write.relationship_kind,
                        scenario_id=None,
                        now=now,
                    )

        if not inserted_ids:
            return []
        placeholders = ",".join(["?"] * len(inserted_ids))
        rows = self._con.execute(
            f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
            f"WHERE id IN ({placeholders})",
            inserted_ids,
        ).fetchall()
        by_id = {str(r[0]): r for r in rows}
        return [_row_from_tuple(by_id[i]) for i in inserted_ids]

    # ---- Validation -------------------------------------------------

    def _validate_feature_ids_exist(self, writes: list[RelationshipWrite]) -> None:
        """In-transaction SELECT that every parent/child feature_id
        in the batch exists in curated.feature. Raises NotFoundError
        with the offending ids in context. Same pattern as the
        IndicatorResultRepository FK validation."""
        from ghsci.storage.errors import NotFoundError

        distinct: set[str] = set()
        for w in writes:
            distinct.add(str(w.parent_feature_id))
            distinct.add(str(w.child_feature_id))
        if not distinct:
            return
        placeholders = ",".join(["?"] * len(distinct))
        params = list(distinct)
        found_rows = self._con.execute(
            f"SELECT id FROM curated.feature WHERE id IN ({placeholders})",
            params,
        ).fetchall()
        found = {str(r[0]) for r in found_rows}
        missing = distinct - found
        if missing:
            raise NotFoundError(
                f"feature_relationship references {len(missing)} unknown "
                f"feature_id(s); first: {next(iter(missing))!r}",
            )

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
        existing = self._con.execute(
            "SELECT 1 FROM curated.feature_relationship_closure "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ? "
            "AND ancestor_feature_id = ? AND descendant_feature_id = ?",
            [
                write.relationship_kind,
                str(write.child_feature_id),
                str(write.parent_feature_id),
            ],
        ).fetchone()
        if existing is not None:
            raise CycleDetectedError(
                "containment cycle would be created",
                context={
                    "parent": str(write.parent_feature_id),
                    "child": str(write.child_feature_id),
                },
            )

    # ---- Retirement -------------------------------------------------

    def _retire_existing_containment(
        self, write: RelationshipWrite, *, now: datetime
    ) -> None:
        """Containment is one-parent-per-child; retire any current
        relationship for this child (regardless of parent), and cascade
        through closure."""
        existing = self._con.execute(
            "SELECT parent_feature_id, child_feature_id "
            "FROM curated.feature_relationship "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ? AND child_feature_id = ?",
            [write.relationship_kind, str(write.child_feature_id)],
        ).fetchall()
        if not existing:
            return

        self._con.execute(
            "UPDATE curated.feature_relationship "
            "SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ? AND child_feature_id = ?",
            [now, write.relationship_kind, str(write.child_feature_id)],
        )
        for parent, child in existing:
            self._retire_closure_for_edge(
                # Stringify so the path comparison (which lives as JSON
                # string-form UUIDs) matches; DuckDB's UUID type returns
                # ``UUID`` Python objects from row tuples.
                parent=str(parent),
                child=str(child),
                kind=write.relationship_kind,
                scenario_id=None,
                now=now,
            )

    def _retire_existing_proximity(
        self, write: RelationshipWrite, *, now: datetime
    ) -> None:
        """Proximity: identity is (parent, child, metric)."""
        self._con.execute(
            "UPDATE curated.feature_relationship "
            "SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ? "
            "AND parent_feature_id = ? AND child_feature_id = ? "
            "AND relationship_metric = ?",
            [
                now,
                write.relationship_kind,
                str(write.parent_feature_id),
                str(write.child_feature_id),
                write.relationship_metric,
            ],
        )

    # ---- Insert -----------------------------------------------------

    def _insert_relationship(self, write: RelationshipWrite, *, now: datetime) -> UUID:
        new_id = uuid4()
        self._con.execute(
            f"INSERT INTO curated.feature_relationship ({_REL_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, FALSE, ?, ?, NULL, TRUE, ?)",
            [
                str(new_id),
                str(write.parent_feature_id),
                str(write.child_feature_id),
                write.relationship_kind,
                write.relationship_metric,
                write.distance_m,
                str(write.derived_from_ingestion_run_id),
                json.dumps(write.metadata_json or {}),
                write.valid_from,
                now,
            ],
        )
        return new_id

    # ---- Closure maintenance ---------------------------------------

    def _maintain_closure_on_insert(
        self,
        *,
        parent: FeatureId,
        child: FeatureId,
        kind: RelationshipKind,
        scenario_id: ScenarioId | None,
        now: datetime,
    ) -> None:
        # Case 1: direct edge.
        self._add_closure_entry(
            ancestor=str(parent),
            descendant=str(child),
            kind=kind,
            depth=1,
            path=[str(parent), str(child)],
            scenario_id=str(scenario_id) if scenario_id else None,
            now=now,
        )

        # Read existing current closure (excluding the row we just inserted).
        scenario_filter = (
            "scenario_id IS NULL" if scenario_id is None else "scenario_id = ?"
        )
        scenario_params = [] if scenario_id is None else [str(scenario_id)]

        ancestors_of_parent = self._con.execute(
            "SELECT ancestor_feature_id, descendant_feature_id, depth, path_json "
            f"FROM curated.feature_relationship_closure "
            f"WHERE is_current = TRUE AND {scenario_filter} "
            "AND relationship_kind = ? "
            "AND descendant_feature_id = ? "
            "AND NOT (ancestor_feature_id = ? AND descendant_feature_id = ?)",
            [
                *scenario_params,
                kind,
                str(parent),
                str(parent),
                str(child),
            ],
        ).fetchall()

        descendants_of_child = self._con.execute(
            "SELECT ancestor_feature_id, descendant_feature_id, depth, path_json "
            f"FROM curated.feature_relationship_closure "
            f"WHERE is_current = TRUE AND {scenario_filter} "
            "AND relationship_kind = ? "
            "AND ancestor_feature_id = ? "
            "AND NOT (ancestor_feature_id = ? AND descendant_feature_id = ?)",
            [
                *scenario_params,
                kind,
                str(child),
                str(parent),
                str(child),
            ],
        ).fetchall()

        # Case 2: ancestors of parent reach child.
        for x_anc, _x_desc, x_depth, x_path_json in ancestors_of_parent:
            x_path = json.loads(x_path_json)
            self._add_closure_entry(
                ancestor=x_anc,
                descendant=str(child),
                kind=kind,
                depth=x_depth + 1,
                path=[*x_path, str(child)],
                scenario_id=str(scenario_id) if scenario_id else None,
                now=now,
            )

        # Case 3: parent reaches descendants of child.
        for _y_anc, y_desc, y_depth, y_path_json in descendants_of_child:
            y_path = json.loads(y_path_json)
            self._add_closure_entry(
                ancestor=str(parent),
                descendant=y_desc,
                kind=kind,
                depth=y_depth + 1,
                path=[str(parent), *y_path],
                scenario_id=str(scenario_id) if scenario_id else None,
                now=now,
            )

        # Case 4: cross-product. The path stitches ancestor-of-parent,
        # parent (last node of x_path), child (first node of y_path),
        # and descendant-of-child. Both endpoints of the just-inserted
        # (parent, child) edge must appear adjacent in the resulting
        # path so _retire_closure_for_edge can match them on retirement
        # — concatenate the two paths verbatim (no slicing).
        for x_anc, _x_desc, x_depth, x_path_json in ancestors_of_parent:
            x_path = json.loads(x_path_json)
            for _y_anc, y_desc, y_depth, y_path_json in descendants_of_child:
                y_path = json.loads(y_path_json)
                self._add_closure_entry(
                    ancestor=x_anc,
                    descendant=y_desc,
                    kind=kind,
                    depth=x_depth + 1 + y_depth,
                    path=[*x_path, *y_path],
                    scenario_id=str(scenario_id) if scenario_id else None,
                    now=now,
                )

    def _add_closure_entry(
        self,
        *,
        ancestor: str,
        descendant: str,
        kind: RelationshipKind,
        depth: int,
        path: list[str],
        scenario_id: str | None,
        now: datetime,
    ) -> None:
        # Per-pair uniqueness for current rows.
        scenario_clause = (
            "scenario_id IS NULL" if scenario_id is None else "scenario_id = ?"
        )
        scenario_params = [] if scenario_id is None else [scenario_id]

        self._con.execute(
            "UPDATE curated.feature_relationship_closure "
            "SET valid_to = ?, is_current = FALSE "
            f"WHERE is_current = TRUE AND {scenario_clause} "
            "AND relationship_kind = ? "
            "AND ancestor_feature_id = ? AND descendant_feature_id = ?",
            [now, *scenario_params, kind, ancestor, descendant],
        )

        new_id = uuid4()
        self._con.execute(
            "INSERT INTO curated.feature_relationship_closure ("
            " id, ancestor_feature_id, descendant_feature_id, "
            " relationship_kind, depth, path_json, scenario_id, "
            " is_removal, valid_from, valid_to, is_current, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, FALSE, ?, NULL, TRUE, ?)",
            [
                str(new_id),
                ancestor,
                descendant,
                kind,
                depth,
                json.dumps(path),
                scenario_id,
                now,
                now,
            ],
        )

    def _retire_closure_for_edge(
        self,
        *,
        parent: str,
        child: str,
        kind: RelationshipKind,
        scenario_id: ScenarioId | None,
        now: datetime,
    ) -> None:
        """Retire every closure row whose path contains ``parent``
        immediately followed by ``child``."""

        scenario_clause = (
            "scenario_id IS NULL" if scenario_id is None else "scenario_id = ?"
        )
        scenario_params = [] if scenario_id is None else [str(scenario_id)]

        rows = self._con.execute(
            "SELECT id, path_json FROM curated.feature_relationship_closure "
            f"WHERE is_current = TRUE AND {scenario_clause} "
            "AND relationship_kind = ?",
            [*scenario_params, kind],
        ).fetchall()

        retire_ids: list[str] = []
        for row_id, path_json in rows:
            path = json.loads(path_json)
            for i in range(len(path) - 1):
                if path[i] == parent and path[i + 1] == child:
                    retire_ids.append(str(row_id))
                    break

        if retire_ids:
            placeholders = ",".join(["?"] * len(retire_ids))
            self._con.execute(
                f"UPDATE curated.feature_relationship_closure "
                f"SET valid_to = ?, is_current = FALSE WHERE id IN ({placeholders})",
                [now, *retire_ids],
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
            rows = self._con.execute(
                f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                "WHERE is_current = TRUE AND scenario_id IS NULL "
                "AND parent_feature_id = ? AND relationship_kind = ?",
                [str(parent_feature_id), relationship_kind],
            ).fetchall()
            return [_row_from_tuple(r) for r in rows]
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
            row = self._con.execute(
                f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                "WHERE is_current = TRUE AND scenario_id IS NULL "
                "AND child_feature_id = ? AND relationship_kind = ? "
                "LIMIT 1",
                [str(child_feature_id), relationship_kind],
            ).fetchone()
            return _row_from_tuple(row) if row is not None else None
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

        if scenario_id is not None:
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

        clauses = [
            "is_current = TRUE",
            "scenario_id IS NULL",
            "relationship_kind = ?",
            "ancestor_feature_id = ?",
        ]
        params: list[Any] = [relationship_kind, str(ancestor_feature_id)]
        if max_depth is not None:
            clauses.append("depth <= ?")
            params.append(int(max_depth))

        rows = self._con.execute(
            "SELECT id, ancestor_feature_id, descendant_feature_id, "
            "       relationship_kind, depth, path_json, scenario_id, "
            "       is_removal, valid_from, valid_to, is_current, created_at "
            "FROM curated.feature_relationship_closure "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id",
            params,
        ).fetchall()
        return [_closure_to_row(*r) for r in rows]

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

        if scenario_id is not None:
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

        clauses = [
            "is_current = TRUE",
            "scenario_id IS NULL",
            "relationship_kind = ?",
            "descendant_feature_id = ?",
        ]
        params: list[Any] = [relationship_kind, str(descendant_feature_id)]
        if max_depth is not None:
            clauses.append("depth <= ?")
            params.append(int(max_depth))

        rows = self._con.execute(
            "SELECT id, ancestor_feature_id, descendant_feature_id, "
            "       relationship_kind, depth, path_json, scenario_id, "
            "       is_removal, valid_from, valid_to, is_current, created_at "
            "FROM curated.feature_relationship_closure "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at, id",
            params,
        ).fetchall()
        return [_closure_to_row(*r) for r in rows]

    # ---- Proximity reads -------------------------------------------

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
            rows = self._con.execute(
                f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                "WHERE is_current = TRUE AND scenario_id IS NULL "
                "AND parent_feature_id = ? "
                "AND relationship_kind = ? "
                "AND relationship_metric = ? "
                "AND distance_m IS NOT NULL AND distance_m <= ?",
                [
                    str(source_feature_id),
                    relationship_kind,
                    relationship_metric,
                    float(max_distance_m),
                ],
            ).fetchall()
            return [_row_from_tuple(r) for r in rows]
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
            rows = self._con.execute(
                f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                "WHERE is_current = TRUE AND scenario_id IS NULL "
                "AND relationship_kind = ?",
                [relationship_kind],
            ).fetchall()
            return [_row_from_tuple(r) for r in rows]
        assert self._scenarios is not None, "scenario repo not bound"
        return apply_relationship_overlay(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
        )


__all__ = ["DuckdbFeatureRelationshipRepository"]
