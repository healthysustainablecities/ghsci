"""DuckDB-backed ``FeatureRelationshipRepository`` with closure maintenance.

The ``FeatureRelationshipRepository`` implementation against DuckDB SQL.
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
from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import duckdb

from ghsci.storage._closure_read import Direction, assert_acyclic_containment
from ghsci.storage._relationship_validation import reject_self_loop, validate_kind
from ghsci.storage.duckdb._shared import aware as _aware
from ghsci.storage.duckdb._shared import (
    bulk_insert_arrow,
    fetch_all_dicts,
    fetch_one_dict,
    fetch_one_row,
    json_field,
    placeholders,
    retire_current_by_ids,
    validate_feature_ids_current,
)
from ghsci.storage.duckdb.input_generation import (
    bump_generations,
    feature_term,
    feature_types_for_ids,
    read_generation,
    relationship_term,
)
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.ids import (
    FeatureId,
    IngestionRunId,
    RelationshipId,
    ScenarioId,
    new_row_id,
)
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipLineage,
    RelationshipMetric,
    RelationshipRow,
    RelationshipWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.row_mapping import relationship_row
from ghsci.storage.scenario_overlay import (
    apply_relationship_overlay,
    compute_scenario_closure,
)

_TRANSITIVE_KINDS: frozenset[RelationshipKind] = frozenset({"spatial_containment"})

# The SCD-2 orphan predicate: a baseline relationship is invalid the moment either
# endpoint feature stops being current. Shared by the per-batch sweep and the
# standalone reconciliation so the condition lives in exactly one place.
_ORPHAN_ENDPOINT_PREDICATE = (
    "(parent_feature_id NOT IN "
    "   (SELECT id FROM curated.feature WHERE is_current = TRUE) "
    " OR child_feature_id NOT IN "
    "   (SELECT id FROM curated.feature WHERE is_current = TRUE))"
)
# NOTE: the per-apply sweep in ``columnar_apply._retire_dependents_of_retired_features``
# deliberately uses the INVERSE formulation (endpoint IN this batch's retired
# ids) so its cost follows the batch. The two must stay semantically paired:
# a change to what counts as an orphan here must be mirrored there.


def _retire_relationships_with_retired_endpoints(
    con: duckdb.DuckDBPyConnection,
    *,
    now: datetime,
    kind: RelationshipKind | None = None,
) -> int:
    """Retire current baseline relationships whose parent OR child feature is no
    longer current; returns the count. ``kind`` scopes to one relationship_kind
    (the per-batch sweep after a re-apply); ``None`` sweeps every kind (the
    standalone reconciliation / audit)."""
    kind_clause = "AND relationship_kind = ? " if kind is not None else ""
    kind_params: list[Any] = [kind] if kind is not None else []
    row = con.execute(
        "UPDATE curated.feature_relationship "
        "SET valid_to = ?, is_current = FALSE "
        "WHERE is_current = TRUE AND scenario_id IS NULL "
        f"{kind_clause}AND {_ORPHAN_ENDPOINT_PREDICATE}",
        [now, *kind_params],
    ).fetchone()
    return int(row[0]) if row else 0


_REL_COLUMNS = (
    "id, parent_feature_id, child_feature_id, relationship_kind, "
    "relationship_metric, distance_m, derived_from_ingestion_run_id, "
    "scenario_id, is_removal, metadata_json, "
    "valid_from, valid_to, is_current, created_at"
)


def _current_identical(con: Any, writes: list[RelationshipWrite]) -> dict[int, str]:
    """Write index -> id of the baseline edge that is already current exactly
    as written: endpoints, kind, metric, distance and metadata (compared as the
    JSON text this writer stores)."""
    import pyarrow as pa

    con.register(
        "_rel_cmp",
        pa.table(
            {
                "idx": list(range(len(writes))),
                "parent": [str(w.parent_feature_id) for w in writes],
                "child": [str(w.child_feature_id) for w in writes],
                "kind": [w.relationship_kind for w in writes],
                "metric": pa.array(
                    [w.relationship_metric for w in writes], type=pa.string()
                ),
                "distance_m": pa.array(
                    [w.distance_m for w in writes], type=pa.float64()
                ),
                "metadata": [json.dumps(w.metadata_json or {}) for w in writes],
            }
        ),
    )
    try:
        rows = con.execute(
            "SELECT c.idx, CAST(r.id AS VARCHAR) FROM _rel_cmp c "
            "JOIN curated.feature_relationship r ON r.is_current = TRUE "
            "AND r.scenario_id IS NULL AND r.relationship_kind = c.kind "
            "AND r.child_feature_id = CAST(c.child AS UUID) "
            "AND r.parent_feature_id = CAST(c.parent AS UUID) "
            "WHERE r.relationship_metric IS NOT DISTINCT FROM c.metric "
            "AND r.distance_m IS NOT DISTINCT FROM c.distance_m "
            "AND NOT r.is_removal "
            "AND CAST(r.metadata_json AS VARCHAR) = c.metadata"
        ).fetchall()
    finally:
        con.unregister("_rel_cmp")
    return {int(idx): rid for idx, rid in rows}


def _row_from_dict(d: dict[str, Any]) -> RelationshipRow:
    return relationship_row(d, json_of=json_field, aware=_aware)


# Synthesized transitive-read rows are not produced by a single ingestion run
# (their ancestry spans the walked edges); no consumer reads this field, so a
# zero sentinel is used.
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
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                "WHERE is_current = TRUE AND scenario_id IS NULL "
                "AND relationship_kind = ?",
                [relationship_kind],
            )
        )
        return [_row_from_dict(r) for r in rows]

    # ---- Write path -------------------------------------------------

    def bulk_upsert_current_relationships(
        self, relationships: Iterable[RelationshipWrite]
    ) -> list[RelationshipRow]:
        writes = list(relationships)
        if not writes:
            return []

        now = datetime.now(UTC)

        # Cheap Python-only validation up front so we don't pay
        # rollback cost on a malformed input.
        for write in writes:
            validate_kind(write)
            reject_self_loop(write)

        with atomic(self._con):
            self._validate_feature_ids_exist(writes)
            child_types = feature_types_for_ids(
                self._con, (write.child_feature_id for write in writes)
            )

            # An edge already current exactly as written is kept, as in the
            # columnar apply; only the others are retired and re-inserted.
            kept = _current_identical(self._con, writes)
            fresh = [w for i, w in enumerate(writes) if i not in kept]
            transitive = [w for w in fresh if _is_transitive(w.relationship_kind)]
            proximity = [w for w in fresh if not _is_transitive(w.relationship_kind)]

            inserted_ids: list[str] = []
            if proximity:
                inserted_ids.extend(self._bulk_handle_proximity(proximity, now=now))
            if transitive:
                inserted_ids.extend(self._bulk_handle_transitive(transitive, now=now))

            # Endpoint-validity sweep (full-set-replacement hygiene): a
            # relationship row is invalid the moment either endpoint feature
            # is retired. The per-child retire inside the handlers only covers
            # children REAPPEARING in this batch; when a loader re-applies with
            # a different child set (e.g. RasterGridLoader after the population
            # raster/AOI changes), the prior set's features are retired by
            # bulk_insert_features but their relationships linger as
            # is_current. Retire any current row of a kind in THIS batch whose
            # parent/child is no longer current. Safe because the runner writes
            # features (with orphan-retirement) BEFORE relationships in one
            # apply_curated_write_batch, and the rows just inserted above have
            # validated-current endpoints so they are never swept. (Transitive
            # reads recompute over the surviving base edges — no closure to
            # sweep.)
            changed_kinds = {w.relationship_kind for w in fresh}
            for kind in {w.relationship_kind for w in writes}:
                if _retire_relationships_with_retired_endpoints(
                    self._con, now=now, kind=kind
                ):
                    changed_kinds.add(kind)
            # A generation moves only when its rows did.
            bump_generations(
                self._con,
                (
                    relationship_term(
                        child_types[str(write.child_feature_id)],
                        write.relationship_kind,
                    )
                    for write in writes
                    if write.relationship_kind in changed_kinds
                ),
            )

        ids = inserted_ids + [kept[i] for i in sorted(kept)]
        if not ids:
            return []
        ph = placeholders(len(ids))
        rows = fetch_all_dicts(
            self._con.execute(
                f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                f"WHERE id IN ({ph})",
                ids,
            )
        )
        by_id = {str(r["id"]): r for r in rows}
        return [_row_from_dict(by_id[i]) for i in ids]

    def retire_current_for_retired_features(self) -> int:
        """Retire current baseline relationships with retired endpoints;
        returns the count (0 == zero-orphan invariant holds)."""
        return _retire_relationships_with_retired_endpoints(
            self._con, now=datetime.now(UTC)
        )

    # ---- Bulk transitive (containment) path ------------------------
    #
    # The per-write loop (cycle-check + retire-existing + insert +
    # closure-maintain) was 6+ SQL roundtrips per write AND the cycle
    # check + retire SELECTs scanned tables that grow O(N) inside the
    # batch. For SamplePointLoader's 30k sample_point→grid_cell
    # containment edges on Las Palmas, this took >25 min inside
    # DuckDB. Rewritten to do bulk-state-fetch, decide-in-Python,
    # bulk-write — same pattern as feature.bulk_insert_features.

    def _bulk_handle_transitive(
        self, writes: list[RelationshipWrite], *, now: datetime
    ) -> list[str]:
        """Bulk containment path. Assumes every write has
        ``_is_transitive(kind) is True``."""
        # Group by kind so the closure queries can filter on a single
        # value (DuckDB's planner handles it as a hash semi-join).

        by_kind: dict[RelationshipKind, list[RelationshipWrite]] = defaultdict(list)
        for w in writes:
            by_kind[w.relationship_kind].append(w)

        all_inserted_ids: list[str] = []
        for kind, group in by_kind.items():
            all_inserted_ids.extend(self._bulk_handle_one_kind(kind, group, now=now))
        return all_inserted_ids

    def _bulk_handle_one_kind(
        self,
        kind: RelationshipKind,
        writes: list[RelationshipWrite],
        *,
        now: datetime,
    ) -> list[str]:
        children_set = {str(w.child_feature_id) for w in writes}
        parents_set = {str(w.parent_feature_id) for w in writes}

        # Intra-batch dependency: a child in this batch is also a parent in
        # this batch (A→B and B→C in one call), or a child appears twice. The
        # bulk per-child retire + bulk insert can't preserve one-parent-per-
        # child in that case, so fall back to the per-edge path. The common
        # case (SamplePointLoader: 30k sample_point→grid_cell where no
        # sample_point is a parent) hits the fast path.
        if children_set & parents_set:
            return self._slow_handle_one_kind(kind, writes, now=now)

        # ---- 1. Cycle check over the base edges -------------------
        # A new edge P→C would create a cycle iff C is already an ancestor of
        # P. Walk up P's ancestor chain via the current base parent map. (No
        # child here is also a parent in this batch, so the DB-only map is
        # sufficient — each edge is checked independently.)
        parent_of = self._fetch_parent_map(kind)
        for w in writes:
            assert_acyclic_containment(
                parent_of,
                str(w.parent_feature_id),
                str(w.child_feature_id),
                context={
                    "parent": str(w.parent_feature_id),
                    "child": str(w.child_feature_id),
                },
            )

        # ---- 2. Bulk retire existing relationships for these children
        # Containment is one-parent-per-child; retire any current
        # relationship for any child in this batch.
        if children_set:
            retire_current_by_ids(
                self._con,
                table="curated.feature_relationship",
                id_column="child_feature_id",
                ids=sorted(children_set),
                now=now,
                extra_predicate="AND scenario_id IS NULL AND relationship_kind = ?",
                extra_params=[kind],
            )

        # ---- 3. Bulk INSERT into feature_relationship --------------
        # Vectorized Arrow ingestion — same pattern as observation /
        # feature, ~3-5x faster than parameterized INSERT VALUES at
        # Las Palmas scale. No closure to maintain: transitive reads
        # recompute over these base edges via a recursive CTE.
        new_ids = [str(new_row_id()) for _ in writes]
        if writes:
            n = len(writes)
            bulk_insert_arrow(
                self._con,
                relation="_rel_bulk_insert",
                columns={
                    "id": new_ids,
                    "parent_feature_id": [str(w.parent_feature_id) for w in writes],
                    "child_feature_id": [str(w.child_feature_id) for w in writes],
                    "relationship_kind": [w.relationship_kind for w in writes],
                    "relationship_metric": [w.relationship_metric for w in writes],
                    "distance_m": [w.distance_m for w in writes],
                    "derived_from_ingestion_run_id": [
                        str(w.derived_from_ingestion_run_id) for w in writes
                    ],
                    "scenario_id": [None] * n,
                    "is_removal": [False] * n,
                    "metadata_json": [
                        json.dumps(w.metadata_json or {}) for w in writes
                    ],
                    "valid_from": [w.valid_from for w in writes],
                    "valid_to": [None] * n,
                    "is_current": [True] * n,
                    "created_at": [now] * n,
                },
                insert_sql=(
                    f"INSERT INTO curated.feature_relationship ({_REL_COLUMNS}) "
                    f"SELECT {_REL_COLUMNS} FROM _rel_bulk_insert"
                ),
            )

        return new_ids

    def _slow_handle_one_kind(
        self,
        kind: RelationshipKind,
        writes: list[RelationshipWrite],
        *,
        now: datetime,
    ) -> list[str]:
        """Per-edge fallback for batches with an intra-batch dependency chain
        (A→B and B→C in the same call) or a child appearing twice. Each edge
        sees the state including edges from earlier in the same batch, so the
        in-memory parent map is updated as we go for both the cycle check and
        one-parent-per-child retirement."""
        parent_of = self._fetch_parent_map(kind)
        inserted_ids: list[str] = []
        for write in writes:
            p, c = str(write.parent_feature_id), str(write.child_feature_id)
            assert_acyclic_containment(
                parent_of, p, c, context={"parent": p, "child": c}
            )
            self._retire_existing_containment(write, now=now)
            new_id = self._insert_relationship(write, now=now)
            inserted_ids.append(str(new_id))
            parent_of[c] = p  # one-parent-per-child: this edge sets c's parent
        return inserted_ids

    def _fetch_parent_map(self, kind: RelationshipKind) -> dict[str, str]:
        """Map each child to its current parent for ``kind`` (containment is
        one-parent-per-child). Used by the walk-up cycle check on write."""
        rows = self._con.execute(
            "SELECT child_feature_id, parent_feature_id "
            "FROM curated.feature_relationship "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ?",
            [kind],
        ).fetchall()
        return {str(child): str(parent) for child, parent in rows}

    # ---- Bulk proximity path ---------------------------------------

    def _bulk_handle_proximity(
        self, writes: list[RelationshipWrite], *, now: datetime
    ) -> list[str]:
        """Proximity (non-transitive) relationships: no cycle check,
        no closure. Bulk retire + bulk insert."""
        # Retire is keyed on (parent, child, kind, metric); the legacy
        # per-write loop runs an UPDATE filtered on those four cols.
        # Bulk-retire by (parent_id, child_id) per (kind, metric).

        by_kind_metric: dict[
            tuple[RelationshipKind, Any | None],
            list[tuple[str, str]],
        ] = defaultdict(list)
        for w in writes:
            by_kind_metric[(w.relationship_kind, w.relationship_metric)].append(
                (str(w.parent_feature_id), str(w.child_feature_id))
            )

        # Retire: per (kind, metric, parent), filter children IN (...).
        for (kind, metric), pairs in by_kind_metric.items():
            metric_clause = (
                "relationship_metric = ?"
                if metric is not None
                else "relationship_metric IS NULL"
            )
            metric_params = [metric] if metric is not None else []
            by_parent: dict[str, list[str]] = defaultdict(list)
            for p, c in pairs:
                by_parent[p].append(c)
            for parent, children_list in by_parent.items():
                retire_current_by_ids(
                    self._con,
                    table="curated.feature_relationship",
                    id_column="child_feature_id",
                    ids=sorted(set(children_list)),
                    now=now,
                    extra_predicate=(
                        "AND scenario_id IS NULL AND relationship_kind = ? "
                        f"AND {metric_clause} AND parent_feature_id = ?"
                    ),
                    extra_params=[kind, *metric_params, parent],
                )

        # Bulk INSERT — vectorized Arrow ingestion.
        new_ids = [str(new_row_id()) for _ in writes]
        if writes:
            n = len(writes)
            bulk_insert_arrow(
                self._con,
                relation="_rel_slow_bulk_insert",
                columns={
                    "id": new_ids,
                    "parent_feature_id": [str(w.parent_feature_id) for w in writes],
                    "child_feature_id": [str(w.child_feature_id) for w in writes],
                    "relationship_kind": [w.relationship_kind for w in writes],
                    "relationship_metric": [w.relationship_metric for w in writes],
                    "distance_m": [w.distance_m for w in writes],
                    "derived_from_ingestion_run_id": [
                        str(w.derived_from_ingestion_run_id) for w in writes
                    ],
                    "scenario_id": [None] * n,
                    "is_removal": [False] * n,
                    "metadata_json": [
                        json.dumps(w.metadata_json or {}) for w in writes
                    ],
                    "valid_from": [w.valid_from for w in writes],
                    "valid_to": [None] * n,
                    "is_current": [True] * n,
                    "created_at": [now] * n,
                },
                insert_sql=(
                    f"INSERT INTO curated.feature_relationship ({_REL_COLUMNS}) "
                    f"SELECT {_REL_COLUMNS} FROM _rel_slow_bulk_insert"
                ),
            )
        return new_ids

    # ---- Validation -------------------------------------------------

    def _validate_feature_ids_exist(self, writes: list[RelationshipWrite]) -> None:
        """In-transaction check that every parent/child feature_id in the
        batch exists in curated.feature (SQL FK dropped in migration 0003)."""
        distinct: set[str] = set()
        for w in writes:
            distinct.add(str(w.parent_feature_id))
            distinct.add(str(w.child_feature_id))
        validate_feature_ids_current(self._con, distinct, entity="feature_relationship")

    # ---- Retirement -------------------------------------------------

    def _retire_existing_containment(
        self, write: RelationshipWrite, *, now: datetime
    ) -> None:
        """Containment is one-parent-per-child; retire any current
        relationship for this child (regardless of parent)."""
        self._con.execute(
            "UPDATE curated.feature_relationship "
            "SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ? AND child_feature_id = ?",
            [now, write.relationship_kind, str(write.child_feature_id)],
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
        new_id = new_row_id()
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
            rows = fetch_all_dicts(
                self._con.execute(
                    f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                    "WHERE is_current = TRUE AND scenario_id IS NULL "
                    "AND parent_feature_id = ? AND relationship_kind = ?",
                    [str(parent_feature_id), relationship_kind],
                )
            )
            return [_row_from_dict(r) for r in rows]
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
            row = fetch_one_dict(
                self._con.execute(
                    f"SELECT {_REL_COLUMNS} FROM curated.feature_relationship "
                    "WHERE is_current = TRUE AND scenario_id IS NULL "
                    "AND child_feature_id = ? AND relationship_kind = ? "
                    "LIMIT 1",
                    [str(child_feature_id), relationship_kind],
                )
            )
            return _row_from_dict(row) if row is not None else None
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

        return self._recompute_transitive(
            source=ancestor_feature_id,
            kind=relationship_kind,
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

        return self._recompute_transitive(
            source=descendant_feature_id,
            kind=relationship_kind,
            direction="ancestors",
            max_depth=max_depth,
        )

    def _recompute_transitive(
        self,
        *,
        source: FeatureId,
        kind: RelationshipKind,
        direction: Direction,
        max_depth: int | None,
    ) -> list[RelationshipRow]:
        """Baseline transitive reads recomputed on read via a recursive CTE
        over the base containment edges (the materialized closure table was
        removed). ``direction="descendants"`` follows parent→child; the result
        rows report ``source`` as parent. Depth ≤ 2 at single-city scale, so
        this is sub-millisecond. The equivalent in-Python walk
        (``_closure_read.bfs_closure``) backs the scenario overlay; the
        feature-relationship contract tests cover both paths."""
        if direction == "descendants":
            seed_col, step_col, step_join = (
                "child_feature_id",
                "r.child_feature_id",
                "r.parent_feature_id = w.node",
            )
        else:
            seed_col, step_col, step_join = (
                "parent_feature_id",
                "r.parent_feature_id",
                "r.child_feature_id = w.node",
            )
        seed_match = (
            "parent_feature_id = ?"
            if direction == "descendants"
            else "child_feature_id = ?"
        )
        # The base graph is an acyclic one-parent-per-child forest, so the
        # recursion always terminates; the depth bound is the max_depth cap
        # (or a defensive ceiling well above the depth-2 hierarchy).
        cap = max_depth if max_depth is not None else 10_000
        rows = self._con.execute(
            "WITH RECURSIVE w(node, depth) AS ("
            f"  SELECT {seed_col}, 1 FROM curated.feature_relationship "
            "  WHERE is_current = TRUE AND scenario_id IS NULL "
            f"    AND relationship_kind = ? AND {seed_match} "
            "  UNION ALL "
            f"  SELECT {step_col}, w.depth + 1 FROM w "
            f"  JOIN curated.feature_relationship r ON {step_join} "
            "    AND r.is_current = TRUE AND r.scenario_id IS NULL "
            "    AND r.relationship_kind = ? "
            "  WHERE w.depth < ? "
            ") SELECT node, MIN(depth) AS depth FROM w GROUP BY node",
            [kind, str(source), kind, cap],
        ).fetchall()

        now = datetime.now(UTC)
        out: list[RelationshipRow] = []
        for node, depth in rows:
            if max_depth is not None and int(depth) > max_depth:
                continue
            neighbor = FeatureId(node)
            out.append(
                RelationshipRow(
                    id=RelationshipId(new_row_id()),
                    parent_feature_id=(
                        source if direction == "descendants" else neighbor
                    ),
                    child_feature_id=(
                        neighbor if direction == "descendants" else source
                    ),
                    relationship_kind=kind,
                    relationship_metric=None,
                    distance_m=None,
                    derived_from_ingestion_run_id=_ZERO_RUN_ID,
                    scenario_id=None,
                    is_removal=False,
                    metadata_json={},
                    valid_from=now,
                    valid_to=None,
                    is_current=True,
                    created_at=now,
                )
            )
        return out

    def list_descendant_ids_of(
        self,
        ancestor_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        descendant_type_slug: str | None = None,
        max_depth: int | None = None,
    ) -> set[FeatureId]:
        """Transitive descendant IDS, with the type filter pushed into SQL.

        The same recursion as ``_recompute_transitive``, but it stops at the
        ids. That matters at city scale: the reporting-scope read wants a set
        of ids, and going through ``list_descendants_of`` to get one costs a
        fabricated ``RelationshipRow`` per node (~125k of them on a real
        project, ~200 MB) plus a second full-table read of the grain's
        features to intersect against — all of it under the DuckDB gate, and
        all of it discarded except the ids. Joining ``curated.feature`` here
        does the same filtering in the engine.
        """
        if not _is_transitive(relationship_kind):
            return set()

        cap = max_depth if max_depth is not None else 10_000
        params: list[Any] = [
            relationship_kind,
            str(ancestor_feature_id),
            relationship_kind,
            cap,
        ]
        type_join = ""
        if descendant_type_slug is not None:
            type_join = (
                "JOIN curated.feature f ON f.id = w.node "
                "  AND f.is_current = TRUE AND f.type_slug = ? "
            )
            params.append(descendant_type_slug)

        rows = self._con.execute(
            "WITH RECURSIVE w(node, depth) AS ("
            "  SELECT child_feature_id, 1 FROM curated.feature_relationship "
            "  WHERE is_current = TRUE AND scenario_id IS NULL "
            "    AND relationship_kind = ? AND parent_feature_id = ? "
            "  UNION ALL "
            "  SELECT r.child_feature_id, w.depth + 1 FROM w "
            "  JOIN curated.feature_relationship r ON r.parent_feature_id = w.node "
            "    AND r.is_current = TRUE AND r.scenario_id IS NULL "
            "    AND r.relationship_kind = ? "
            "  WHERE w.depth < ? "
            f") SELECT DISTINCT w.node FROM w {type_join}",
            params,
        ).fetchall()
        return {FeatureId(r[0]) for r in rows}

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
            rows = fetch_all_dicts(
                self._con.execute(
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
                )
            )
            return [_row_from_dict(r) for r in rows]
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

    def digest_current_relationship_lineage(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
    ) -> str:
        """Order-independent identity of the current relationship lineage —
        the ``(id, derived_from_ingestion_run_id)`` pairs the fingerprint
        hashes, with ``list_relationship_lineage_by_kind``'s exact predicate
        (both endpoint currency joins, baseline ``scenario_id IS NULL``).
        Backs the indicators' cheap reuse key."""
        relationship_generation = read_generation(
            self._con, relationship_term(child_type_slug, relationship_kind)
        )
        child_generation = read_generation(self._con, feature_term(child_type_slug))
        if relationship_generation is not None and child_generation is not None:
            return (
                f"generations:relationship={relationship_generation};"
                f"child_features={child_generation}"
            )
        row = fetch_one_row(
            self._con.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  r.id || ':' || r.derived_from_ingestion_run_id, '|' ORDER BY r.id)),"
                "  'empty') "
                "FROM curated.feature_relationship r "
                "JOIN curated.feature pf "
                "  ON pf.id = r.parent_feature_id AND pf.is_current = TRUE "
                "JOIN curated.feature cf "
                "  ON cf.id = r.child_feature_id AND cf.is_current = TRUE "
                "WHERE r.is_current = TRUE AND r.scenario_id IS NULL "
                "AND r.relationship_kind = ? AND cf.type_slug = ?",
                [relationship_kind, child_type_slug],
            )
        )
        return f"{row[0]}|{row[1]}"

    def count_current_children_by_parent(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
        parent_type_slug: str,
    ) -> dict[FeatureId, int]:
        """Vectorized baseline containment count with endpoint-currency guards."""
        rows = self._con.execute(
            "SELECT r.parent_feature_id, count(*) "
            "FROM curated.feature_relationship r "
            "JOIN curated.feature pf ON pf.id = r.parent_feature_id "
            "  AND pf.is_current = TRUE AND pf.type_slug = ? "
            "JOIN curated.feature cf ON cf.id = r.child_feature_id "
            "  AND cf.is_current = TRUE AND cf.type_slug = ? "
            "WHERE r.is_current = TRUE AND r.scenario_id IS NULL "
            "  AND r.relationship_kind = ? "
            "GROUP BY r.parent_feature_id",
            [parent_type_slug, child_type_slug, relationship_kind],
        ).fetchall()
        return {FeatureId(parent_id): int(count) for parent_id, count in rows}

    def list_relationship_lineage_by_kind(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
    ) -> list[RelationshipLineage]:
        """The lineage pair the fingerprint needs, without building
        ``RelationshipRow``s it will throw away.

        ``_input_resolver``'s SQL-pushdown path fetches these rows *only* so
        ``_relationship_lineage_tuple`` can hash ``(id,
        derived_from_ingestion_run_id)`` — the kernel receives the pre-aggregated
        ``dict[parent, float]`` and never sees them. Materialising the full row
        parses ``relationship_metric``/JSON columns through Pydantic per row; on a
        Las-Palmas-scale region that is ~29k rows per rollup indicator for two
        fields.

        Same predicate as ``list_relationships_by_kind`` — including the
        is_current endpoint joins — so the fingerprint hashes exactly the same
        set. Baseline only: the pushdown that calls this is already gated on
        ``scenario_id is None``, and an overlay cannot be applied to a projection
        that omits the overlaid columns.
        """
        sql = (
            "SELECT r.id, r.derived_from_ingestion_run_id, "
            "r.parent_feature_id, r.child_feature_id "
            "FROM curated.feature_relationship r "
            "JOIN curated.feature pf "
            "  ON pf.id = r.parent_feature_id AND pf.is_current = TRUE "
            "JOIN curated.feature cf "
            "  ON cf.id = r.child_feature_id AND cf.is_current = TRUE "
            "WHERE r.is_current = TRUE AND r.scenario_id IS NULL "
            "AND r.relationship_kind = ?"
        )
        params: list[Any] = [relationship_kind]
        if child_type_slug:
            sql += " AND cf.type_slug = ?"
            params.append(child_type_slug)
        return [
            RelationshipLineage(
                id=r[0],
                derived_from_ingestion_run_id=r[1],
                parent_feature_id=r[2],
                child_feature_id=r[3],
            )
            for r in self._con.execute(sql, params).fetchall()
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
            # child_type_slug. A relationship row can be current while a
            # parent/child feature was retired by an orphaning re-apply
            # (different source_record_ref set) — without the join those
            # dangling rows leak to the indicator grouping. The
            # child-type filter also disambiguates a kind shared by
            # multiple loaders (spatial_containment = region→grid_cell
            # AND grid_cell→sample_point); the prior code returned both
            # and relied on the worker's parent-only post-filter.
            rel_cols = ", ".join(f"r.{c.strip()}" for c in _REL_COLUMNS.split(","))
            sql = (
                f"SELECT {rel_cols} FROM curated.feature_relationship r "
                "JOIN curated.feature pf "
                "  ON pf.id = r.parent_feature_id AND pf.is_current = TRUE "
                "JOIN curated.feature cf "
                "  ON cf.id = r.child_feature_id AND cf.is_current = TRUE "
                "WHERE r.is_current = TRUE AND r.scenario_id IS NULL "
                "AND r.relationship_kind = ?"
            )
            params: list[Any] = [relationship_kind]
            # Empty child_type_slug = "don't filter by child type" (the
            # aggregate_by_parent path passes "" and filters by PARENT type
            # instead). The is_current endpoint gating above always applies.
            if child_type_slug:
                sql += " AND cf.type_slug = ?"
                params.append(child_type_slug)
            rows = fetch_all_dicts(self._con.execute(sql, params))
            return [_row_from_dict(r) for r in rows]
        assert self._scenarios is not None, "scenario repo not bound"
        return apply_relationship_overlay(
            baseline=self._baseline_current_of_kind(relationship_kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=relationship_kind,
        )


__all__ = ["DuckdbFeatureRelationshipRepository"]
