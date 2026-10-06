"""Postgres ``FeatureRelationshipRepository`` — typed edges between features.

Three v1 kinds, and the write path splits on one distinction the schema also
makes: `spatial_containment` is TRANSITIVE and one-parent-per-child, the two
proximity kinds are neither. That is why the migration carries two partial unique
indexes rather than one, and why there are two handlers here.

There is no materialized closure. Transitive descendants and ancestors are
recomputed on read by recursive CTE over the base edges — the same decision the
baseline made when the closure table was removed for having no readers and a
dangerous maintenance path. Containment is depth <= 2 at single-city scale.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from psycopg.types.json import Jsonb

from ghsci.storage._closure_read import assert_acyclic_containment
from ghsci.storage._fk import (
    inactive_feature_ids_error,
    unknown_feature_ids_error,
)
from ghsci.storage._relationship_validation import reject_self_loop, validate_kind
from ghsci.storage.ids import (
    FeatureId,
    IngestionRunId,
    ProjectId,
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
from ghsci_server.storage_postgres._connection import PostgresConnections
from ghsci_server.storage_postgres._rows import aware_identity, dict_cursor, json_or
from ghsci_server.storage_postgres.input_generation import (
    bump_generations,
    feature_term,
    read_generation,
    relationship_term,
)

Direction = Literal["descendants", "ancestors"]

_TRANSITIVE_KINDS: frozenset[RelationshipKind] = frozenset({"spatial_containment"})

_COLUMNS = (
    "id, parent_feature_id, child_feature_id, relationship_kind, "
    "relationship_metric, distance_m, derived_from_ingestion_run_id, scenario_id, "
    "is_removal, metadata_json, valid_from, valid_to, is_current, created_at"
)
_R_COLUMNS = ", ".join(f"r.{c}" for c in _COLUMNS.split(", "))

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

# Synthesized transitive-read rows are not produced by one ingestion run — their
# ancestry spans the walked edges — and no consumer reads the field.
_ZERO_RUN_ID = IngestionRunId(UUID("00000000-0000-0000-0000-000000000000"))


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
            self._validate_features_current(conn, endpoints)
            child_types = self._feature_types(
                conn, {str(w.child_feature_id) for w in writes}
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
                    f"SELECT {_COLUMNS} FROM feature_relationship WHERE id = ANY(%s)",
                    (ids,),
                )
                by_id = {str(r["id"]): r for r in cur.fetchall()}
        return [_row(by_id[i]) for i in ids]

    def _current_identical(
        self, conn: Any, writes: list[RelationshipWrite]
    ) -> dict[int, str]:
        """Write index -> id of the baseline edge that is already current
        exactly as written: endpoints, kind, metric, distance and metadata."""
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
                [str(w.parent_feature_id) for w in writes],
                [str(w.child_feature_id) for w in writes],
                [w.relationship_kind for w in writes],
                [w.relationship_metric for w in writes],
                [w.distance_m for w in writes],
                [Jsonb(w.metadata_json or {}) for w in writes],
                self._project_id,
            ),
        ).fetchall()
        return {int(idx) - 1: str(rid) for idx, rid in rows}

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

    # -- single-level reads ------------------------------------------

    def list_children_of(
        self,
        parent_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        child_type_slug: str | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        del child_type_slug
        if scenario_id is not None:
            return [
                r
                for r in self._overlaid(relationship_kind, scenario_id)
                if r.parent_feature_id == parent_feature_id
            ]
        return self._all(
            f"SELECT {_COLUMNS} FROM feature_relationship {_BASELINE} "
            "AND parent_feature_id = %s AND relationship_kind = %s",
            (self._project_id, parent_feature_id, relationship_kind),
        )

    def list_parent_of(
        self,
        child_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        scenario_id: ScenarioId | None = None,
    ) -> RelationshipRow | None:
        if scenario_id is not None:
            for r in self._overlaid(relationship_kind, scenario_id):
                if r.child_feature_id == child_feature_id:
                    return r
            return None
        rows = self._all(
            f"SELECT {_COLUMNS} FROM feature_relationship {_BASELINE} "
            "AND child_feature_id = %s AND relationship_kind = %s LIMIT 1",
            (self._project_id, child_feature_id, relationship_kind),
        )
        return rows[0] if rows else None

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
        if scenario_id is not None:
            return [
                r
                for r in self._overlaid(relationship_kind, scenario_id)
                if r.parent_feature_id == source_feature_id
                and r.relationship_metric == relationship_metric
                and r.distance_m is not None
                and r.distance_m <= max_distance_m
            ]
        return self._all(
            f"SELECT {_COLUMNS} FROM feature_relationship {_BASELINE} "
            "AND parent_feature_id = %s AND relationship_kind = %s "
            "AND relationship_metric = %s AND distance_m IS NOT NULL "
            "AND distance_m <= %s",
            (
                self._project_id,
                source_feature_id,
                relationship_kind,
                relationship_metric,
                float(max_distance_m),
            ),
        )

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

    # -- transitive reads --------------------------------------------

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
        return self._transitive(
            ancestor_feature_id,
            relationship_kind,
            "descendants",
            max_depth,
            scenario_id,
        )

    def list_ancestors_of(
        self,
        descendant_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        max_depth: int | None = None,
        scenario_id: ScenarioId | None = None,
    ) -> list[RelationshipRow]:
        return self._transitive(
            descendant_feature_id,
            relationship_kind,
            "ancestors",
            max_depth,
            scenario_id,
        )

    def list_descendant_ids_of(
        self,
        ancestor_feature_id: FeatureId,
        *,
        relationship_kind: RelationshipKind,
        descendant_type_slug: str | None = None,
        max_depth: int | None = None,
    ) -> set[FeatureId]:
        """The same closure as `list_descendants_of`, stopped at the ids, with
        the type filter pushed into SQL.

        That matters at city scale: the reporting-scope read wants membership,
        and going through `list_descendants_of` to get it costs a fabricated row
        per node — around 125k of them on a real project — plus a second full
        read of the grain's features to intersect against.
        """
        if not _is_transitive(relationship_kind):
            return set()
        sql, params = self._closure_query(
            ancestor_feature_id, relationship_kind, "descendants", max_depth
        )
        sql = (
            f"WITH RECURSIVE {sql} SELECT w.node FROM w "
            "JOIN feature f ON f.project_id = %s AND f.id = w.node AND f.is_current"
        )
        params = (*params, self._project_id)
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
                [str(w.parent_feature_id) for w in writes],
                [str(w.child_feature_id) for w in writes],
                [w.relationship_kind for w in writes],
                [w.relationship_metric for w in writes],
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
        conn.execute(
            "INSERT INTO feature_relationship (id, project_id, parent_feature_id, "
            "child_feature_id, relationship_kind, relationship_metric, distance_m, "
            "derived_from_ingestion_run_id, scenario_id, is_removal, metadata_json, "
            "valid_from, valid_to, is_current, created_at) "
            "SELECT u.id, %s, u.parent, u.child, u.kind, u.metric, u.distance, "
            "u.run, NULL, false, u.metadata, u.valid_from, NULL, true, %s "
            "FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], "
            "%s::relationship_kind[], %s::relationship_metric[], "
            "%s::double precision[], %s::uuid[], %s::jsonb[], %s::timestamptz[]) "
            "AS u(id, parent, child, kind, metric, distance, run, metadata, valid_from)",
            (
                self._project_id,
                now,
                [i for i, _ in rows],
                [str(w.parent_feature_id) for _, w in rows],
                [str(w.child_feature_id) for _, w in rows],
                [w.relationship_kind for _, w in rows],
                [w.relationship_metric for _, w in rows],
                [w.distance_m for _, w in rows],
                [str(w.derived_from_ingestion_run_id) for _, w in rows],
                [Jsonb(w.metadata_json or {}) for _, w in rows],
                [w.valid_from for _, w in rows],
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

    def _validate_features_current(self, conn: Any, ids: set[str]) -> None:
        """Both endpoints must exist AND be current. The foreign keys cover
        existence; currency is the half they cannot express, and an edge to a
        just-retired feature is invisible to every read."""
        if not ids:
            return
        rows = conn.execute(
            "SELECT id, is_current FROM feature WHERE project_id = %s AND id = ANY(%s)",
            (self._project_id, sorted(ids)),
        ).fetchall()
        found = {str(r[0]) for r in rows}
        missing = ids - found
        if missing:
            raise unknown_feature_ids_error("feature_relationship", missing)
        inactive = {str(fid) for fid, is_current in rows if not is_current}
        if inactive:
            raise inactive_feature_ids_error("feature_relationship", inactive)

    def _feature_types(self, conn: Any, ids: set[str]) -> dict[str, str]:
        rows = conn.execute(
            "SELECT id, type_slug FROM feature WHERE project_id = %s AND id = ANY(%s)",
            (self._project_id, sorted(ids)),
        ).fetchall()
        return {str(r[0]): r[1] for r in rows}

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

    def _closure_query(
        self,
        source: FeatureId,
        kind: RelationshipKind,
        direction: Direction,
        max_depth: int | None,
    ) -> tuple[str, tuple[Any, ...]]:
        """The recursive term, shared by the row read and the id read.

        The base graph is an acyclic one-parent-per-child forest, so the
        recursion terminates on its own; the depth bound is the caller's cap, or
        a defensive ceiling far above the depth-2 hierarchy this actually has.
        """
        if direction == "descendants":
            seed, step, join = (
                "child_feature_id",
                "r.child_feature_id",
                "r.parent_feature_id = w.node",
            )
            seed_match = "parent_feature_id = %s"
        else:
            seed, step, join = (
                "parent_feature_id",
                "r.parent_feature_id",
                "r.child_feature_id = w.node",
            )
            seed_match = "child_feature_id = %s"
        cap = max_depth if max_depth is not None else 10_000
        sql = (
            "w(node, depth) AS ("
            f"  SELECT {seed}, 1 FROM feature_relationship "
            "  WHERE project_id = %s AND is_current AND scenario_id IS NULL "
            f"    AND relationship_kind = %s AND {seed_match} "
            "  UNION ALL "
            f"  SELECT {step}, w.depth + 1 FROM w "
            f"  JOIN feature_relationship r ON {join} "
            "    AND r.project_id = %s AND r.is_current AND r.scenario_id IS NULL "
            "    AND r.relationship_kind = %s "
            "  WHERE w.depth < %s"
            ")"
        )
        return sql, (self._project_id, kind, source, self._project_id, kind, cap)

    def _transitive(
        self,
        source: FeatureId,
        kind: RelationshipKind,
        direction: Direction,
        max_depth: int | None,
        scenario_id: ScenarioId | None,
    ) -> list[RelationshipRow]:
        if not _is_transitive(kind):
            return []
        if scenario_id is not None:
            assert self._scenarios is not None, "scenario repo not bound"
            return compute_scenario_closure(
                baseline=self._baseline_of_kind(kind),
                scenarios=self._scenarios,
                scenario_id=scenario_id,
                relationship_kind=kind,
                source_feature_id=source,
                direction=direction,
                max_depth=max_depth,
            )
        sql, params = self._closure_query(source, kind, direction, max_depth)
        with self._connections.connection() as conn:
            rows = conn.execute(
                f"WITH RECURSIVE {sql} "
                "SELECT node, MIN(depth) AS depth FROM w GROUP BY node",
                params,
            ).fetchall()
        now = datetime.now(UTC)
        out: list[RelationshipRow] = []
        for node, depth in rows:
            if max_depth is not None and int(depth) > max_depth:
                continue
            neighbour = FeatureId(node)
            out.append(
                RelationshipRow(
                    id=RelationshipId(new_row_id()),
                    parent_feature_id=source
                    if direction == "descendants"
                    else neighbour,
                    child_feature_id=neighbour
                    if direction == "descendants"
                    else source,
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


__all__ = ["PostgresFeatureRelationshipRepository"]
