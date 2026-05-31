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
from collections import defaultdict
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

        now = datetime.now(UTC)

        # Cheap Python-only validation up front so we don't pay
        # rollback cost on a malformed input.
        for write in writes:
            self._validate_kind(write)
            self._reject_self_loop(write)

        with atomic(self._con):
            self._validate_feature_ids_exist(writes)

            transitive = [w for w in writes if _is_transitive(w.relationship_kind)]
            proximity = [w for w in writes if not _is_transitive(w.relationship_kind)]

            inserted_ids: list[str] = []
            if proximity:
                inserted_ids.extend(self._bulk_handle_proximity(proximity, now=now))
            if transitive:
                inserted_ids.extend(self._bulk_handle_transitive(transitive, now=now))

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
        children = [str(w.child_feature_id) for w in writes]
        parents = [str(w.parent_feature_id) for w in writes]
        children_set = set(children)
        parents_set = set(parents)

        # Intra-batch dependency check: if any child in this batch is
        # also a parent in this batch (A→B and B→C in one call), the
        # bulk closure prefetch is stale by the time the second edge
        # is processed. Fall back to the per-write loop for
        # correctness. The common case (SamplePointLoader: 30k
        # sample_point→grid_cell where no sample_point is a parent)
        # hits the fast path.
        if children_set & parents_set:
            return self._slow_handle_one_kind(kind, writes, now=now)

        # ---- 1. Bulk cycle check ----------------------------------
        # Cycle = closure already has (ancestor=child, descendant=parent)
        # for this kind. Fetch every such row in ONE query rather than
        # N per-edge SELECTs.
        cycle_rows = self._fetch_closure_rows(
            kind=kind,
            ancestor_in=children_set,
            descendant_in=parents_set,
        )
        cycle_pairs: set[tuple[str, str]] = {(str(r[0]), str(r[1])) for r in cycle_rows}
        for w in writes:
            if (str(w.child_feature_id), str(w.parent_feature_id)) in cycle_pairs:
                raise CycleDetectedError(
                    "containment cycle would be created",
                    context={
                        "parent": str(w.parent_feature_id),
                        "child": str(w.child_feature_id),
                    },
                )

        # ---- 2. Bulk retire existing relationships for these children
        # Containment is one-parent-per-child; retire any current
        # relationship for any child in this batch.
        existing_for_children = self._fetch_existing_containment(kind, children_set)
        edges_to_retire_in_closure: list[tuple[str, str]] = [
            (str(p), str(c)) for p, c in existing_for_children
        ]
        if children_set:
            _CHUNK = 5000
            children_list = sorted(children_set)
            for start in range(0, len(children_list), _CHUNK):
                chunk = children_list[start : start + _CHUNK]
                placeholders = ",".join(["?"] * len(chunk))
                self._con.execute(
                    "UPDATE curated.feature_relationship "
                    "SET valid_to = ?, is_current = FALSE "
                    "WHERE is_current = TRUE AND scenario_id IS NULL "
                    "AND relationship_kind = ? "
                    f"AND child_feature_id IN ({placeholders})",
                    [now, kind, *chunk],
                )
        self._retire_closure_for_edges(
            edges=edges_to_retire_in_closure, kind=kind, scenario_id=None, now=now
        )

        # ---- 3. Bulk INSERT into feature_relationship --------------
        # Vectorized Arrow ingestion — same pattern as observation /
        # feature, ~3-5x faster than parameterized INSERT VALUES at
        # Las Palmas scale.
        new_ids = [str(uuid4()) for _ in writes]
        if writes:
            import pyarrow as _pa

            n = len(writes)
            table = _pa.table(
                {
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
                }
            )
            self._con.register("_rel_bulk_insert", table)
            try:
                self._con.execute(
                    f"INSERT INTO curated.feature_relationship ({_REL_COLUMNS}) "
                    f"SELECT {_REL_COLUMNS} FROM _rel_bulk_insert"
                )
            finally:
                self._con.unregister("_rel_bulk_insert")

        # ---- 4. Bulk maintain closure -----------------------------
        # Pre-fetch all closure rows that could contribute to new
        # transitive edges (ancestors of parents, descendants of
        # children). For the common "leaf-parent" case
        # (SamplePointLoader writing sample_point→grid_cell where
        # grid_cell has no ancestors yet and sample_point has no
        # descendants), both fetches return empty and we land exactly
        # one closure row per write.
        ancestors_of_parents = self._fetch_closure_rows(
            kind=kind, descendant_in=parents_set
        )
        descendants_of_children = self._fetch_closure_rows(
            kind=kind, ancestor_in=children_set
        )
        # Build per-parent / per-child indexes.
        by_descendant: dict[str, list[tuple[str, int, list[str]]]] = defaultdict(list)
        for anc, desc, depth, path_json in ancestors_of_parents:
            by_descendant[str(desc)].append(
                (str(anc), int(depth), json.loads(path_json))
            )
        by_ancestor: dict[str, list[tuple[str, int, list[str]]]] = defaultdict(list)
        for anc, desc, depth, path_json in descendants_of_children:
            by_ancestor[str(anc)].append((str(desc), int(depth), json.loads(path_json)))

        # Compose closure inserts in Python.
        closure_rows: list[tuple[str, str, RelationshipKind, int, str, datetime]] = []
        for w in writes:
            p, c = str(w.parent_feature_id), str(w.child_feature_id)
            # Case 1: direct edge.
            closure_rows.append((p, c, kind, 1, json.dumps([p, c]), now))
            # Case 2: ancestors of parent reach child.
            for anc, anc_depth, anc_path in by_descendant.get(p, []):
                closure_rows.append(
                    (
                        anc,
                        c,
                        kind,
                        anc_depth + 1,
                        json.dumps([*anc_path, c]),
                        now,
                    )
                )
            # Case 3: parent reaches descendants of child.
            for desc, desc_depth, desc_path in by_ancestor.get(c, []):
                closure_rows.append(
                    (
                        p,
                        desc,
                        kind,
                        desc_depth + 1,
                        json.dumps([p, *desc_path]),
                        now,
                    )
                )
            # Case 4: cross-product (ancestor → descendant via this edge).
            for anc, anc_depth, anc_path in by_descendant.get(p, []):
                for desc, desc_depth, desc_path in by_ancestor.get(c, []):
                    closure_rows.append(
                        (
                            anc,
                            desc,
                            kind,
                            anc_depth + 1 + desc_depth,
                            json.dumps([*anc_path, *desc_path]),
                            now,
                        )
                    )

        # Retire any prior closure entries with matching (ancestor,
        # descendant, kind) in chunks. Composite IN is awkward with
        # casts (see feature.py history); use unique sets per side.
        retire_anc_desc: list[tuple[str, str]] = [(a, d) for a, d, *_ in closure_rows]
        if retire_anc_desc:
            # Group by ancestor for chunked UPDATEs (typical batches
            # have many child writes against a few parents → few
            # unique ancestors).
            by_anc: dict[str, list[str]] = defaultdict(list)
            for a, d in retire_anc_desc:
                by_anc[a].append(d)
            _RETIRE_CHUNK = 5000
            for anc, descs in by_anc.items():
                # De-dup descendants per ancestor.
                unique_descs = sorted(set(descs))
                for start in range(0, len(unique_descs), _RETIRE_CHUNK):
                    chunk_d = unique_descs[start : start + _RETIRE_CHUNK]
                    placeholders = ",".join(["?"] * len(chunk_d))
                    self._con.execute(
                        "UPDATE curated.feature_relationship_closure "
                        "SET valid_to = ?, is_current = FALSE "
                        "WHERE is_current = TRUE AND scenario_id IS NULL "
                        "AND relationship_kind = ? "
                        "AND ancestor_feature_id = ? "
                        f"AND descendant_feature_id IN ({placeholders})",
                        [now, kind, anc, *chunk_d],
                    )

        # Bulk INSERT closure rows — vectorized Arrow ingestion.
        if closure_rows:
            import pyarrow as _pa

            n = len(closure_rows)
            table = _pa.table(
                {
                    "id": [str(uuid4()) for _ in closure_rows],
                    "ancestor_feature_id": [r[0] for r in closure_rows],
                    "descendant_feature_id": [r[1] for r in closure_rows],
                    "relationship_kind": [r[2] for r in closure_rows],
                    "depth": [r[3] for r in closure_rows],
                    "path_json": [r[4] for r in closure_rows],
                    "scenario_id": [None] * n,
                    "is_removal": [False] * n,
                    "valid_from": [r[5] for r in closure_rows],
                    "valid_to": [None] * n,
                    "is_current": [True] * n,
                    "created_at": [r[5] for r in closure_rows],
                }
            )
            self._con.register("_clos_bulk_insert", table)
            try:
                self._con.execute(
                    "INSERT INTO curated.feature_relationship_closure ("
                    " id, ancestor_feature_id, descendant_feature_id, "
                    " relationship_kind, depth, path_json, scenario_id, "
                    " is_removal, valid_from, valid_to, is_current, created_at) "
                    "SELECT id, ancestor_feature_id, descendant_feature_id, "
                    " relationship_kind, depth, path_json, scenario_id, "
                    " is_removal, valid_from, valid_to, is_current, created_at "
                    "FROM _clos_bulk_insert"
                )
            finally:
                self._con.unregister("_clos_bulk_insert")

        return new_ids

    def _slow_handle_one_kind(
        self,
        kind: RelationshipKind,
        writes: list[RelationshipWrite],
        *,
        now: datetime,
    ) -> list[str]:
        """Per-write fallback for batches with intra-batch dependency
        chains (A→B and B→C in the same call). Keeps the legacy
        semantics where each edge sees the state including edges from
        earlier in the same batch."""
        inserted_ids: list[str] = []
        for write in writes:
            self._reject_cycle(write)
            self._retire_existing_containment(write, now=now)
            new_id = self._insert_relationship(write, now=now)
            inserted_ids.append(str(new_id))
            self._maintain_closure_on_insert(
                parent=write.parent_feature_id,
                child=write.child_feature_id,
                kind=write.relationship_kind,
                scenario_id=None,
                now=now,
            )
        return inserted_ids

    def _fetch_closure_rows(
        self,
        *,
        kind: RelationshipKind,
        ancestor_in: set[str] | None = None,
        descendant_in: set[str] | None = None,
    ) -> list[tuple[Any, Any, Any, Any]]:
        """Bulk-fetch closure rows filtered by kind + ancestor and/or
        descendant set membership. Returns
        (ancestor_id, descendant_id, depth, path_json) tuples. Empty
        sets → empty result."""
        clauses = [
            "is_current = TRUE",
            "scenario_id IS NULL",
            "relationship_kind = ?",
        ]
        params: list[Any] = [kind]
        if ancestor_in is not None:
            if not ancestor_in:
                return []
            placeholders = ",".join(["?"] * len(ancestor_in))
            clauses.append(f"ancestor_feature_id IN ({placeholders})")
            params.extend(sorted(ancestor_in))
        if descendant_in is not None:
            if not descendant_in:
                return []
            placeholders = ",".join(["?"] * len(descendant_in))
            clauses.append(f"descendant_feature_id IN ({placeholders})")
            params.extend(sorted(descendant_in))
        sql = (
            "SELECT ancestor_feature_id, descendant_feature_id, depth, path_json "
            "FROM curated.feature_relationship_closure "
            f"WHERE {' AND '.join(clauses)}"
        )
        return self._con.execute(sql, params).fetchall()

    def _fetch_existing_containment(
        self, kind: RelationshipKind, children: set[str]
    ) -> list[tuple[Any, Any]]:
        """Bulk-fetch (parent, child) pairs of current containment
        relationships whose children fall in ``children``."""
        if not children:
            return []
        placeholders = ",".join(["?"] * len(children))
        return self._con.execute(
            "SELECT parent_feature_id, child_feature_id "
            "FROM curated.feature_relationship "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ? "
            f"AND child_feature_id IN ({placeholders})",
            [kind, *sorted(children)],
        ).fetchall()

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
        _RETIRE_CHUNK = 5000
        for (kind, metric), pairs in by_kind_metric.items():
            by_parent: dict[str, list[str]] = defaultdict(list)
            for p, c in pairs:
                by_parent[p].append(c)
            for parent, children_list in by_parent.items():
                unique_c = sorted(set(children_list))
                for start in range(0, len(unique_c), _RETIRE_CHUNK):
                    chunk = unique_c[start : start + _RETIRE_CHUNK]
                    placeholders = ",".join(["?"] * len(chunk))
                    metric_clause = (
                        "relationship_metric = ?"
                        if metric is not None
                        else "relationship_metric IS NULL"
                    )
                    metric_params = [metric] if metric is not None else []
                    self._con.execute(
                        "UPDATE curated.feature_relationship "
                        "SET valid_to = ?, is_current = FALSE "
                        "WHERE is_current = TRUE AND scenario_id IS NULL "
                        "AND relationship_kind = ? "
                        f"AND {metric_clause} "
                        "AND parent_feature_id = ? "
                        f"AND child_feature_id IN ({placeholders})",
                        [now, kind, *metric_params, parent, *chunk],
                    )

        # Bulk INSERT — vectorized Arrow ingestion.
        new_ids = [str(uuid4()) for _ in writes]
        if writes:
            import pyarrow as _pa

            n = len(writes)
            table = _pa.table(
                {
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
                }
            )
            self._con.register("_rel_slow_bulk_insert", table)
            try:
                self._con.execute(
                    f"INSERT INTO curated.feature_relationship ({_REL_COLUMNS}) "
                    f"SELECT {_REL_COLUMNS} FROM _rel_slow_bulk_insert"
                )
            finally:
                self._con.unregister("_rel_slow_bulk_insert")
        return new_ids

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
        # Stringify happens inside ``_retire_closure_for_edges`` so the path
        # comparison (JSON string-form UUIDs) matches DuckDB's UUID objects.
        self._retire_closure_for_edges(
            edges=existing,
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
        # path so _retire_closure_for_edges can match them on retirement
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

    def _retire_closure_for_edges(
        self,
        *,
        edges: Iterable[tuple[Any, Any]],
        kind: RelationshipKind,
        scenario_id: ScenarioId | None,
        now: datetime,
    ) -> None:
        """Retire every closure row whose path contains ANY of the given
        ``(parent, child)`` pairs as consecutive nodes.

        Batched: scans the current closure rows for this kind ONCE and
        matches every pair in a single Python pass, instead of a
        full-table scan per edge (the prior per-edge version was O(edges ×
        closure_rows) inside one transaction — quadratic at city scale).
        """
        pairs = {(str(p), str(c)) for p, c in edges}
        if not pairs:
            return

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
                if (path[i], path[i + 1]) in pairs:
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
