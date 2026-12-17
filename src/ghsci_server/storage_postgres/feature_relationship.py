"""Postgres ``FeatureRelationshipRepository`` — typed edges between features.

Three v1 kinds, and the write path splits on one distinction the schema also
makes: `spatial_containment` is TRANSITIVE and one-parent-per-child, the two
proximity kinds are neither. That is why the migration carries two partial unique
indexes rather than one, and why there are two handlers here.

There is no materialized closure. Transitive descendants are recomputed on read
by recursive CTE over the base edges — the same decision the
baseline made when the closure table was removed for having no readers and a
dangerous maintenance path. Containment is depth <= 2 at single-city scale.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from ghsci.storage._closure_read import assert_acyclic_containment
from ghsci.storage._relationship_validation import reject_self_loop, validate_kind
from ghsci.storage.ids import (
    FeatureId,
    ProjectId,
    ScenarioId,
    new_row_id,
)
from ghsci.storage.interfaces.feature_relationship import (
    RelationshipKind,
    RelationshipLineage,
    RelationshipRow,
    RelationshipWrite,
)
from ghsci.storage.interfaces.scenario import ScenarioRepository
from ghsci.storage.row_mapping import relationship_row
from ghsci.storage.scenario_overlay import apply_relationship_overlay
from ghsci_server.storage_postgres._bulk import insert_rows, windows
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import (
    aware_identity,
    dict_cursor,
    feature_types_for_ids,
    json_or,
    validate_feature_ids_current,
)
from ghsci_server.storage_postgres.input_generation import (
    bump_generations,
    feature_term,
    read_generation,
    relationship_term,
)

_TRANSITIVE_KINDS: frozenset[RelationshipKind] = frozenset({"spatial_containment"})

_COLUMNS = (
    "id, parent_feature_id, child_feature_id, relationship_kind, "
    "relationship_metric, distance_m, derived_from_ingestion_run_id, scenario_id, "
    "is_removal, metadata_json, valid_from, valid_to, is_current, created_at"
)
_R_COLUMNS = ", ".join(f"r.{c}" for c in _COLUMNS.split(", "))

#: ``feature_relationship``'s columns as ``insert_rows`` writes them.
_RELATIONSHIP_COLUMNS = (
    ("id", "uuid"),
    ("project_id", "uuid"),
    ("parent_feature_id", "uuid"),
    ("child_feature_id", "uuid"),
    ("relationship_kind", "relationship_kind"),
    ("relationship_metric", "relationship_metric"),
    ("distance_m", "double precision"),
    ("derived_from_ingestion_run_id", "uuid"),
    ("scenario_id", "uuid"),
    ("is_removal", "boolean"),
    ("metadata_json", "jsonb"),
    ("valid_from", "timestamptz"),
    ("valid_to", "timestamptz"),
    ("is_current", "boolean"),
    ("created_at", "timestamptz"),
)
_BASELINE = "WHERE project_id = %s AND is_current AND scenario_id IS NULL"

# Both endpoints joined on currency. A relationship row can be current while a
# parent or child feature was retired by an orphaning re-apply, and without these
# joins those dangling rows leak into indicator grouping.
#
# Every join to `feature` in this module also carries `project_id`, and that is
# load-bearing rather than decorative. Since 0011 `feature` is partitioned by
# `project_id` with a `(project_id, id)` primary key and NO index on `id` alone,
# so naming only `id` gives the planner neither the key nor partition pruning:
# it visits EVERY project's partition, and the cost grows with the number of
# projects the deployment holds rather than with the size of the one being read.
#
# Measured on the deployment: the orphan-retire UPDATE below sat `active` for 29
# minutes on a metro region with the Python worker idle at 6% CPU waiting on it.
# Locally, adding the predicate took that statement's endpoint sub-plan from
# cost 9010.51 to 16.90 — full index scans of every partition becoming one
# `(project_id, id)` lookup each.
#
# It cannot change any result: `feature_id` implies its project, and since 0011
# the foreign key is composite, so an edge's endpoints are guaranteed to be in
# its own project. The predicate only tells the planner what the schema already
# guarantees.
_ENDPOINTS_CURRENT = (
    "FROM feature_relationship r "
    "JOIN feature pf ON pf.project_id = r.project_id "
    "AND pf.id = r.parent_feature_id AND pf.is_current "
    "JOIN feature cf ON cf.project_id = r.project_id "
    "AND cf.id = r.child_feature_id AND cf.is_current "
    "WHERE r.project_id = %s AND r.is_current AND r.scenario_id IS NULL "
    "AND r.relationship_kind = %s"
)


def _is_transitive(kind: RelationshipKind) -> bool:
    return kind in _TRANSITIVE_KINDS


def _row(d: dict[str, Any]) -> RelationshipRow:
    return relationship_row(d, json_of=json_or, aware=aware_identity)


class PostgresFeatureRelationshipRepository:
    def __init__(
        self,
        connections: PostgresConnections,
        project_id: ProjectId,
        scenarios: ScenarioRepository | None = None,
    ) -> None:
        self._connections = connections
        self._project_id = project_id
        self._scenarios = scenarios

    # -- write -------------------------------------------------------

    def bulk_upsert_current_relationships(
        self, relationships: Iterable[RelationshipWrite]
    ) -> list[RelationshipRow]:
        writes = list(relationships)
        if not writes:
            return []
        # Python-only validation first, so a malformed input costs no rollback.
        for write in writes:
            validate_kind(write)
            reject_self_loop(write)

        now = datetime.now(UTC)
        with self._connections.connection() as conn, conn.transaction():
            endpoints = {str(w.parent_feature_id) for w in writes} | {
                str(w.child_feature_id) for w in writes
            }
            validate_feature_ids_current(
                conn, self._project_id, endpoints, entity="feature_relationship"
            )
            child_types = feature_types_for_ids(
                conn, self._project_id, {str(w.child_feature_id) for w in writes}
            )

            # An edge already current exactly as written is kept, as in the
            # columnar apply; only the others are retired and re-inserted.
            kept = self._current_identical(conn, writes)
            fresh = [w for i, w in enumerate(writes) if i not in kept]
            transitive = [w for w in fresh if _is_transitive(w.relationship_kind)]
            proximity = [w for w in fresh if not _is_transitive(w.relationship_kind)]
            inserted: list[str] = []
            if proximity:
                inserted.extend(self._handle_proximity(conn, proximity, now))
            if transitive:
                inserted.extend(self._handle_transitive(conn, transitive, now))

            # Endpoint-validity sweep. The per-child retire above only covers
            # children REAPPEARING in this batch; when a loader re-applies with a
            # different child set the prior set's features are retired by
            # bulk_insert_features while their edges linger current. Safe here
            # because the runner writes features before relationships in one
            # batch, and the rows just inserted have validated-current endpoints.
            changed_kinds = {w.relationship_kind for w in fresh}
            for kind in {w.relationship_kind for w in writes}:
                if self._retire_orphan_endpoints(conn, now, kind=kind):
                    changed_kinds.add(kind)
            # A generation moves only when its rows did.
            bump_generations(
                conn,
                self._project_id,
                (
                    relationship_term(
                        child_types[str(w.child_feature_id)], w.relationship_kind
                    )
                    for w in writes
                    if w.relationship_kind in changed_kinds
                ),
            )
            ids = inserted + [kept[i] for i in sorted(kept)]
            if not ids:
                return []
            with dict_cursor(conn) as cur:
                cur.execute(
                    f"SELECT {_COLUMNS} FROM feature_relationship "
                    "WHERE project_id = %s AND id = ANY(%s)",
                    (self._project_id, ids),
                )
                by_id = {str(r["id"]): r for r in cur.fetchall()}
        return [_row(by_id[i]) for i in ids]

    def _current_identical(
        self, conn: Any, writes: list[RelationshipWrite]
    ) -> dict[int, str]:
        """Write index -> id of the baseline edge that is already current
        exactly as written: endpoints, kind, metric, distance and metadata."""
        found: dict[int, str] = {}
        for start, window in windows(writes):
            rows = conn.execute(
                "SELECT u.idx, r.id FROM unnest(%s::uuid[], %s::uuid[], "
                "%s::relationship_kind[], %s::relationship_metric[], "
                "%s::double precision[], %s::jsonb[]) WITH ORDINALITY "
                "AS u(parent, child, kind, metric, distance_m, metadata, idx) "
                "JOIN feature_relationship r ON r.project_id = %s AND r.is_current "
                "AND r.scenario_id IS NULL AND r.relationship_kind = u.kind "
                "AND r.child_feature_id = u.child AND r.parent_feature_id = u.parent "
                "WHERE r.relationship_metric IS NOT DISTINCT FROM u.metric "
                "AND r.distance_m IS NOT DISTINCT FROM u.distance_m "
                "AND NOT r.is_removal AND r.metadata_json = u.metadata",
                (
                    [str(w.parent_feature_id) for w in window],
                    [str(w.child_feature_id) for w in window],
                    [w.relationship_kind for w in window],
                    [w.relationship_metric for w in window],
                    [w.distance_m for w in window],
                    [Jsonb(w.metadata_json or {}) for w in window],
                    self._project_id,
                ),
            ).fetchall()
            found.update({start + int(idx) - 1: str(rid) for idx, rid in rows})
        return found

    def count_current_for_retired_features(self) -> int:
        with self._connections.connection() as conn:
            row = conn.execute(
                "SELECT count(*) FROM feature_relationship r "
                "JOIN feature p ON p.project_id = r.project_id "
                "  AND p.id = r.parent_feature_id "
                "JOIN feature c ON c.project_id = r.project_id "
                "  AND c.id = r.child_feature_id "
                "WHERE r.project_id = %s AND r.is_current "
                "AND r.scenario_id IS NULL "
                "AND NOT (p.is_current AND c.is_current)",
                (self._project_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def retire_current_for_retired_features(self) -> int:
        """Retire baseline edges with a retired endpoint. The generations of what was
        retired move with it: an unbumped retirement leaves every digest of those edges
        as it was."""
        with self._connections.unit_of_work(), self._connections.connection() as conn:
            moved = [
                relationship_term(child_type_slug, kind)
                for child_type_slug, kind in conn.execute(
                    "SELECT DISTINCT cf.type_slug, r.relationship_kind "
                    "FROM feature_relationship r "
                    "JOIN feature cf ON cf.project_id = r.project_id "
                    "  AND cf.id = r.child_feature_id "
                    "WHERE r.project_id = %s AND r.is_current "
                    "AND r.scenario_id IS NULL AND ("
                    "  NOT EXISTS (SELECT 1 FROM feature f "
                    "              WHERE f.project_id = r.project_id "
                    "                AND f.id = r.parent_feature_id AND f.is_current) "
                    "  OR NOT EXISTS (SELECT 1 FROM feature f "
                    "                 WHERE f.project_id = r.project_id "
                    "                   AND f.id = r.child_feature_id "
                    "                   AND f.is_current))",
                    (self._project_id,),
                ).fetchall()
            ]
            retired = self._retire_orphan_endpoints(conn, datetime.now(UTC), kind=None)
            bump_generations(conn, self._project_id, moved)
        return retired

    # -- reads -------------------------------------------------------

    def list_relationships_by_kind(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        if scenario_id is not None:
            return self._overlaid(relationship_kind, scenario_id)
        # An empty child_type_slug means "do not filter by child type" — the
        # aggregate_by_parent path passes "" and filters by PARENT type instead.
        # The endpoint-currency joins always apply.
        sql = f"SELECT {_R_COLUMNS} {_ENDPOINTS_CURRENT}"
        params: list[Any] = [self._project_id, relationship_kind]
        if child_type_slug:
            sql += " AND cf.type_slug = %s"
            params.append(child_type_slug)
        return self._all(sql, tuple(params))

    def list_relationship_lineage_by_kind(
        self, *, relationship_kind: RelationshipKind, child_type_slug: str
    ) -> list[RelationshipLineage]:
        """The two fingerprint fields, without building rows the caller discards.

        Same predicate as `list_relationships_by_kind`, so the fingerprint hashes
        exactly the same set. Baseline only: the pushdown that calls this is
        already gated on `scenario_id is None`, and an overlay cannot be applied
        to a projection that omits the overlaid columns.
        """
        sql = (
            "SELECT r.id, r.derived_from_ingestion_run_id, r.parent_feature_id, "
            f"r.child_feature_id {_ENDPOINTS_CURRENT}"
        )
        params: list[Any] = [self._project_id, relationship_kind]
        if child_type_slug:
            sql += " AND cf.type_slug = %s"
            params.append(child_type_slug)
        with self._connections.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [
            RelationshipLineage(
                id=r[0],
                derived_from_ingestion_run_id=r[1],
                parent_feature_id=r[2],
                child_feature_id=r[3],
            )
            for r in rows
        ]

    def count_current_children_by_parent(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
        parent_type_slug: str,
    ) -> dict[FeatureId, int]:
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT r.parent_feature_id, count(*) "
                "FROM feature_relationship r "
                "JOIN feature pf ON pf.project_id = r.project_id "
                "AND pf.id = r.parent_feature_id AND pf.is_current "
                "  AND pf.type_slug = %s "
                "JOIN feature cf ON cf.project_id = r.project_id "
                "AND cf.id = r.child_feature_id AND cf.is_current "
                "  AND cf.type_slug = %s "
                "WHERE r.project_id = %s AND r.is_current AND r.scenario_id IS NULL "
                "AND r.relationship_kind = %s GROUP BY r.parent_feature_id",
                (
                    parent_type_slug,
                    child_type_slug,
                    self._project_id,
                    relationship_kind,
                ),
            ).fetchall()
        return {FeatureId(parent): int(count) for parent, count in rows}

    def current_parent_by_child(
        self,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str,
        parent_type_slug: str,
    ) -> dict[FeatureId, FeatureId]:
        with self._connections.connection() as conn:
            rows = conn.execute(
                "SELECT r.child_feature_id, min(r.parent_feature_id::text)::uuid "
                "FROM feature_relationship r "
                "JOIN feature pf ON pf.project_id = r.project_id "
                "AND pf.id = r.parent_feature_id AND pf.is_current "
                "  AND pf.type_slug = %s "
                "JOIN feature cf ON cf.project_id = r.project_id "
                "AND cf.id = r.child_feature_id AND cf.is_current "
                "  AND cf.type_slug = %s "
                "WHERE r.project_id = %s AND r.is_current AND r.scenario_id IS NULL "
                "AND r.relationship_kind = %s GROUP BY r.child_feature_id",
                (
                    parent_type_slug,
                    child_type_slug,
                    self._project_id,
                    relationship_kind,
                ),
            ).fetchall()
        return {FeatureId(child): FeatureId(parent) for child, parent in rows}

    # -- transitive reads --------------------------------------------

    def list_descendant_ids_of(
        self,
        ancestor_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        descendant_type_slug: str | None = None,
        max_depth: int | None = None,
    ) -> set[FeatureId]:
        """Transitive descendant ids, with the type filter pushed into SQL.

        That matters at city scale: the reporting-scope read wants membership,
        and a row per node would cost around 125k fabricated rows on a real
        project plus a second full read of the grain's features to intersect
        against.

        The base graph is an acyclic one-parent-per-child forest, so the
        recursion terminates on its own; the depth bound is the caller's cap, or
        a defensive ceiling far above the depth-2 hierarchy this actually has.
        """
        if not _is_transitive(relationship_kind):
            return set()
        cap = max_depth if max_depth is not None else 10_000
        sql = (
            "WITH RECURSIVE w(node, depth) AS ("
            "  SELECT child_feature_id, 1 FROM feature_relationship "
            "  WHERE project_id = %s AND is_current AND scenario_id IS NULL "
            "    AND relationship_kind = %s AND parent_feature_id = %s "
            "  UNION ALL "
            "  SELECT r.child_feature_id, w.depth + 1 FROM w "
            "  JOIN feature_relationship r ON r.parent_feature_id = w.node "
            "    AND r.project_id = %s AND r.is_current AND r.scenario_id IS NULL "
            "    AND r.relationship_kind = %s "
            "  WHERE w.depth < %s"
            ") SELECT w.node FROM w "
            "JOIN feature f ON f.project_id = %s AND f.id = w.node AND f.is_current"
        )
        params: tuple[Any, ...] = (
            self._project_id,
            relationship_kind,
            ancestor_feature_id,
            self._project_id,
            relationship_kind,
            cap,
            self._project_id,
        )
        if descendant_type_slug:
            sql += " AND f.type_slug = %s"
            params = (*params, descendant_type_slug)
        with self._connections.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        return {FeatureId(r[0]) for r in rows}

    # -- digest ------------------------------------------------------

    def digest_current_relationship_lineage(
        self, *, relationship_kind: RelationshipKind, child_type_slug: str
    ) -> str:
        with self._connections.connection() as conn:
            relationship = read_generation(
                conn,
                self._project_id,
                relationship_term(child_type_slug, relationship_kind),
            )
            child = read_generation(
                conn, self._project_id, feature_term(child_type_slug)
            )
            if relationship is not None and child is not None:
                return f"generations:relationship={relationship};child_features={child}"
            row = conn.execute(
                "SELECT count(*), COALESCE(md5(string_agg("
                "  r.id || ':' || r.derived_from_ingestion_run_id, '|' ORDER BY r.id)),"
                "  'empty') " + _ENDPOINTS_CURRENT + " AND cf.type_slug = %s",
                (self._project_id, relationship_kind, child_type_slug),
            ).fetchone()
        assert row is not None
        return f"{row[0]}|{row[1]}"

    # -- internals: write --------------------------------------------

    def _handle_transitive(
        self, conn: Any, writes: list[RelationshipWrite], now: datetime
    ) -> list[str]:
        by_kind: dict[RelationshipKind, list[RelationshipWrite]] = defaultdict(list)
        for w in writes:
            by_kind[w.relationship_kind].append(w)
        out: list[str] = []
        for kind, group in by_kind.items():
            out.extend(self._handle_one_transitive_kind(conn, kind, group, now))
        return out

    def _handle_one_transitive_kind(
        self,
        conn: Any,
        kind: RelationshipKind,
        writes: list[RelationshipWrite],
        now: datetime,
    ) -> list[str]:
        children = {str(w.child_feature_id) for w in writes}
        parents = {str(w.parent_feature_id) for w in writes}
        parent_of = self._parent_map(conn, kind)

        if children & parents:
            # Intra-batch dependency: a child here is also a parent here (A→B
            # and B→C in one call), or a child appears twice. Bulk retire plus
            # bulk insert cannot preserve one-parent-per-child in that case, so
            # each edge is applied in turn against state that includes the
            # earlier ones. The common case — 30k sample_point→grid_cell edges
            # where no sample_point is a parent — takes the fast path.
            out: list[str] = []
            for w in writes:
                parent, child = str(w.parent_feature_id), str(w.child_feature_id)
                assert_acyclic_containment(
                    parent_of, parent, child, context={"parent": parent, "child": child}
                )
                self._retire_containment(conn, now, kind, [child])
                new_id = str(new_row_id())
                self._insert(conn, [(new_id, w)], now)
                out.append(new_id)
                parent_of[child] = parent
            return out

        # A new edge P→C makes a cycle iff C is already an ancestor of P. No
        # child here is also a parent, so each edge can be checked independently
        # against the stored map.
        for w in writes:
            parent, child = str(w.parent_feature_id), str(w.child_feature_id)
            assert_acyclic_containment(
                parent_of, parent, child, context={"parent": parent, "child": child}
            )
        # Containment is one-parent-per-child: retire any current edge of this
        # kind for any child in the batch.
        self._retire_containment(conn, now, kind, sorted(children))
        new_ids = [str(new_row_id()) for _ in writes]
        self._insert(conn, list(zip(new_ids, writes, strict=True)), now)
        return new_ids

    def _handle_proximity(
        self, conn: Any, writes: list[RelationshipWrite], now: datetime
    ) -> list[str]:
        """No cycle check and no closure — identity is the whole edge.

        One retire statement over unnested quadruples, where the baseline groups
        by (kind, metric, parent) in Python and issues a statement per group.
        `IS NOT DISTINCT FROM` on the metric because a NULL metric must match a
        NULL metric; the schema's index says the same thing with NULLS NOT
        DISTINCT.
        """
        for _, window in windows(writes):
            conn.execute(
                "UPDATE feature_relationship SET valid_to = %s, is_current = false "
                "FROM unnest(%s::uuid[], %s::uuid[], %s::relationship_kind[], "
                "%s::relationship_metric[]) AS t(parent, child, kind, metric) "
                "WHERE feature_relationship.project_id = %s "
                "AND feature_relationship.is_current "
                "AND feature_relationship.scenario_id IS NULL "
                "AND feature_relationship.parent_feature_id = t.parent "
                "AND feature_relationship.child_feature_id = t.child "
                "AND feature_relationship.relationship_kind = t.kind "
                "AND feature_relationship.relationship_metric IS NOT DISTINCT FROM t.metric",
                (
                    now,
                    [str(w.parent_feature_id) for w in window],
                    [str(w.child_feature_id) for w in window],
                    [w.relationship_kind for w in window],
                    [w.relationship_metric for w in window],
                    self._project_id,
                ),
            )
        new_ids = [str(new_row_id()) for _ in writes]
        self._insert(conn, list(zip(new_ids, writes, strict=True)), now)
        return new_ids

    def _retire_containment(
        self, conn: Any, now: datetime, kind: RelationshipKind, children: list[str]
    ) -> None:
        if not children:
            return
        conn.execute(
            "UPDATE feature_relationship SET valid_to = %s, is_current = false "
            "WHERE project_id = %s AND is_current AND scenario_id IS NULL "
            "AND relationship_kind = %s AND child_feature_id = ANY(%s)",
            (now, self._project_id, kind, children),
        )

    def _retire_orphan_endpoints(
        self, conn: Any, now: datetime, *, kind: RelationshipKind | None
    ) -> int:
        """Retire baseline edges whose parent OR child is no longer current.

        `NOT EXISTS` twice rather than the baseline's two `NOT IN` subqueries:
        the two forms differ when the inner set contains a NULL, and an
        anti-join is what the planner can drive from the endpoint indexes.

        Both probes carry `f.project_id = r.project_id`, and it is load-bearing
        rather than decorative — see the module note on partition pruning.
        """
        clause = "AND relationship_kind = %s " if kind is not None else ""
        params: list[Any] = [now, self._project_id, *([kind] if kind else [])]
        cur = conn.execute(
            "UPDATE feature_relationship r SET valid_to = %s, is_current = false "
            "WHERE r.project_id = %s AND r.is_current AND r.scenario_id IS NULL "
            f"{clause}AND ("
            "  NOT EXISTS (SELECT 1 FROM feature f "
            "              WHERE f.project_id = r.project_id "
            "                AND f.id = r.parent_feature_id AND f.is_current) "
            "  OR NOT EXISTS (SELECT 1 FROM feature f "
            "                 WHERE f.project_id = r.project_id "
            "                   AND f.id = r.child_feature_id AND f.is_current))",
            params,
        )
        return int(cur.rowcount or 0)

    def _insert(
        self, conn: Any, rows: list[tuple[str, RelationshipWrite]], now: datetime
    ) -> None:
        insert_rows(
            conn,
            "feature_relationship",
            _RELATIONSHIP_COLUMNS,
            (
                (
                    relationship_id,
                    self._project_id,
                    str(w.parent_feature_id),
                    str(w.child_feature_id),
                    w.relationship_kind,
                    w.relationship_metric,
                    w.distance_m,
                    str(w.derived_from_ingestion_run_id),
                    None,
                    False,
                    Jsonb(w.metadata_json or {}),
                    w.valid_from,
                    None,
                    True,
                    now,
                )
                for relationship_id, w in rows
            ),
        )

    def _parent_map(self, conn: Any, kind: RelationshipKind) -> dict[str, str]:
        """Each child's current parent for `kind`. Containment is
        one-parent-per-child, so this is the graph the cycle check walks."""
        rows = conn.execute(
            "SELECT child_feature_id, parent_feature_id FROM feature_relationship "
            f"{_BASELINE} AND relationship_kind = %s",
            (self._project_id, kind),
        ).fetchall()
        return {str(child): str(parent) for child, parent in rows}

    # -- internals: read ---------------------------------------------

    def _all(self, query: str, params: tuple[Any, ...]) -> list[RelationshipRow]:
        with self._connections.connection() as conn, dict_cursor(conn) as cur:
            cur.execute(query, params)
            return [_row(r) for r in cur.fetchall()]

    def _baseline_of_kind(self, kind: RelationshipKind) -> list[RelationshipRow]:
        return self._all(
            f"SELECT {_COLUMNS} FROM feature_relationship {_BASELINE} "
            "AND relationship_kind = %s",
            (self._project_id, kind),
        )

    def _overlaid(
        self, kind: RelationshipKind, scenario_id: ScenarioId
    ) -> list[RelationshipRow]:
        assert self._scenarios is not None, "scenario repo not bound"
        return apply_relationship_overlay(
            baseline=self._baseline_of_kind(kind),
            scenarios=self._scenarios,
            scenario_id=scenario_id,
            relationship_kind=kind,
        )


__all__ = ["PostgresFeatureRelationshipRepository"]
