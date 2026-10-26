"""Columnar curated-batch apply.

The columnar batch carries parallel typed arrays rather than a list of Pydantic
objects, and it exists because building millions of Python objects to write
millions of rows is the cost that dominates a metro-scale apply.

The DuckDB adapter honours that by registering Arrow tables as relations and
doing the identity work as set operations. Postgres reaches the same place
through `unnest` over array parameters — which is what every insert in this
adapter already uses, so the columnar path here is not a separate mechanism, it
is the ordinary one applied to arrays the caller already had.

The DECISIONS are the row path's, restated only where the columnar shape changes
how they are expressed. Where this file guards an assumption the columnar loaders
make — children are this batch's fresh features and never parents — it raises
rather than silently mis-handling the general case, exactly as the baseline does.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg.types.json import Jsonb

from ghsci.loaders.columnar import ColumnarCuratedBatch, LiteRow
from ghsci.performance import task_performance_phase
from ghsci.storage.errors import CycleDetectedError, PreconditionFailedError
from ghsci.storage.ids import new_row_id
from ghsci_server.storage_postgres._partitions import analyze_project_partition
from ghsci_server.storage_postgres.input_generation import (
    GenerationTerm,
    bump_generations,
    feature_term,
    observation_term,
    relationship_term,
)

# Rows per bind. The baseline windows its Arrow buffers at the same size, for
# the same reason: peak memory for the conversion-and-insert boundary should not
# scale with the city.
_WRITE_WINDOW = 100_000


def apply_columnar_batch(
    project_backend: Any, batch: ColumnarCuratedBatch
) -> dict[str, list[Any]]:
    now = datetime.now(UTC)
    connections = project_backend._connections  # noqa: SLF001 - same package
    project_id = project_backend.project_id

    with connections.unit_of_work(), connections.connection() as conn:
        with task_performance_phase("persist_curated.features"):
            applied_ids, applied_features, features_changed, retired_ids = (
                _apply_features(conn, project_id, batch, now)
            )
        # The same inter-repo hygiene ordering as the row path — scoped to the
        # features THIS batch retired, so the sweeps cost follows the batch
        # rather than project history (the startup reconcile audits residue).
        with task_performance_phase("persist_curated.retire_dependents"):
            dependent_terms = _retire_dependents_of_retired_features(
                conn, project_id, retired_ids, now
            )
        with task_performance_phase("persist_curated.observations"):
            applied_obs, observations_changed = _apply_observations(
                conn, project_id, batch, applied_ids, now
            )
        with task_performance_phase("persist_curated.relationships"):
            applied_rels, relationships_changed = _apply_relationships(
                project_backend, conn, project_id, batch, applied_ids, now
            )

        # A generation moves only when its rows did: an unchanged re-apply must
        # leave the indicators' reuse keys alone.
        terms: list[GenerationTerm] = list(dependent_terms)
        if features_changed:
            terms.append(feature_term(batch.features.type_slug))
        if observations_changed:
            assert batch.observations is not None
            terms.append(
                observation_term(
                    batch.features.type_slug, batch.observations.attribute_key
                )
            )
        if relationships_changed:
            assert batch.relationships is not None
            terms.append(
                relationship_term(
                    batch.features.type_slug, batch.relationships.relationship_kind
                )
            )
        bump_generations(conn, project_id, terms)

    return {
        "features": applied_features,
        "observations": applied_obs,
        "relationships": applied_rels,
    }


def _layer_srid(conn: Any, project_id: Any, type_slug: str) -> int:
    """The layer's storage SRID, for stamping at insert — canonical 4326,
    except `sample_point`, which lives in the network sentinel's metric CRS
    (same resolution as `PostgresFeatureRepository._layer_crs`)."""
    from ghsci_server.storage_postgres.tile import _srid

    if type_slug != "sample_point":
        return 4326
    row = conn.execute(
        "SELECT attributes_json ->> 'target_crs' FROM feature "
        "WHERE project_id = %s AND is_current AND type_slug = 'network' LIMIT 1",
        (project_id,),
    ).fetchone()
    if row is None or not row[0]:
        return 4326
    return _srid(str(row[0]))


def _retire_dependents_of_retired_features(
    conn: Any, project_id: Any, retired_ids: list[str], now: datetime
) -> list[GenerationTerm]:
    """Retire current observations and relationships referencing features this
    batch just retired. Scoped: cost follows the batch, not project history.

    Returns the generation terms those retirements move, for the caller to bump (see
    the DuckDB counterpart: rows that stop being current are a change, and the batch's
    own terms do not name them)."""
    if not retired_ids:
        return []
    # Read BEFORE the updates: afterwards the rows no longer match. Every probe carries
    # `project_id` (partition pruning).
    moved: list[GenerationTerm] = [
        observation_term(type_slug, attribute_key)
        for type_slug, attribute_key in conn.execute(
            "SELECT DISTINCT f.type_slug, o.attribute_key FROM observation o "
            "JOIN feature f ON f.project_id = o.project_id AND f.id = o.feature_id "
            "WHERE o.project_id = %s AND o.is_current "
            "AND o.feature_id = ANY(%s::uuid[])",
            (project_id, retired_ids),
        ).fetchall()
    ]
    moved += [
        relationship_term(child_type_slug, kind)
        for child_type_slug, kind in conn.execute(
            "SELECT DISTINCT cf.type_slug, r.relationship_kind "
            "FROM feature_relationship r "
            "JOIN feature cf ON cf.project_id = r.project_id "
            "  AND cf.id = r.child_feature_id "
            "WHERE r.project_id = %s AND r.is_current AND r.scenario_id IS NULL AND ("
            " r.parent_feature_id = ANY(%s::uuid[])"
            " OR r.child_feature_id = ANY(%s::uuid[]))",
            (project_id, retired_ids, retired_ids),
        ).fetchall()
    ]
    conn.execute(
        "UPDATE observation SET valid_to = %s, is_current = false "
        "WHERE project_id = %s AND is_current "
        "AND feature_id = ANY(%s::uuid[])",
        (now, project_id, retired_ids),
    )
    conn.execute(
        "UPDATE feature_relationship SET valid_to = %s, is_current = false "
        "WHERE project_id = %s AND is_current AND scenario_id IS NULL AND ("
        " parent_feature_id = ANY(%s::uuid[])"
        " OR child_feature_id = ANY(%s::uuid[]))",
        (now, project_id, retired_ids, retired_ids),
    )
    return moved


def _apply_features(
    conn: Any, project_id: Any, batch: ColumnarCuratedBatch, now: datetime
) -> tuple[list[str], list[LiteRow], bool, list[str]]:
    f = batch.features
    n = len(f)
    ftype, src, run_id = (
        str(f.feature_type_id),
        str(f.source_id),
        str(f.ingestion_run_id),
    )
    refs = list(f.source_record_ref)

    # Duplicate identity tuples, found as a set operation rather than a Python
    # dict over every ref. Reported by the two write indices, as the row path
    # reports them, because it is the caller's own data that is wrong.
    duplicate = conn.execute(
        "SELECT ref, min(idx), max(idx) FROM unnest(%s::text[]) "
        "WITH ORDINALITY AS t(ref, idx) GROUP BY ref HAVING count(*) > 1 "
        "ORDER BY min(idx) LIMIT 1",
        (refs,),
    ).fetchone()
    if duplicate is not None:
        raise PreconditionFailedError(
            "FeatureWrite batch has duplicate identity tuples: "
            f"writes #{duplicate[1] - 1} and #{duplicate[2] - 1} share "
            f"(feature_type_id={ftype!r}, source_id={src!r}, "
            f"source_record_ref={duplicate[0]!r})",
        )

    # One scan of `feature` joined against the batch's refs, deciding existence
    # and unchangedness together.
    existing_ids: list[str | None] = [None] * n
    unchanged: list[bool] = [False] * n
    rows = conn.execute(
        "SELECT t.idx, f.id, f.type_slug, f.name, f.attributes_json, "
        "ST_AsBinary(f.geometry) FROM feature f "
        "JOIN unnest(%s::text[]) WITH ORDINALITY AS t(ref, idx) "
        "  ON t.ref = f.source_record_ref "
        "WHERE f.project_id = %s AND f.is_current "
        "AND f.feature_type_id = %s AND f.source_id = %s",
        (refs, project_id, ftype, src),
    ).fetchall()
    for idx, existing_id, type_slug, name, attrs, geometry in rows:
        i = int(idx) - 1
        existing_ids[i] = str(existing_id)
        unchanged[i] = (
            type_slug == f.type_slug
            and name == f.name
            and (attrs or {}) == (f.attributes_json[i] or {})
            and bytes(geometry) == f.geometry_wkb[i]
        )

    # Run-scoped orphan retirement over the same array.
    # RETURNING collects the retired ids so the dependent-row sweeps stay
    # scoped to this batch instead of anti-joining the whole project.
    retired_ids = [
        str(row[0])
        for row in conn.execute(
            "UPDATE feature SET valid_to = %s, is_current = false "
            "WHERE project_id = %s AND is_current AND feature_type_id = %s "
            "AND source_id = %s AND source_record_ref <> ALL(%s) "
            "AND ingestion_run_id <> %s RETURNING id",
            (now, project_id, ftype, src, refs, run_id),
        ).fetchall()
    ]
    orphan_changed = bool(retired_ids)

    applied_ids: list[str] = []
    insert_pos: list[int] = []
    insert_ids: list[str] = []
    retire_refs: list[str] = []
    deterministic: list[int] = []

    for i in range(n):
        prior = existing_ids[i]
        if prior is not None and unchanged[i]:
            applied_ids.append(prior)  # branch 1: no-op
            continue
        if prior is not None:
            retire_refs.append(refs[i])  # branch 3: retire, fresh id
            retired_ids.append(prior)
            new_id = str(new_row_id())
        else:
            new_id = str(f.ids[i])  # branch 2: first insert by IDENTITY
            deterministic.append(len(insert_ids))
        applied_ids.append(new_id)
        insert_pos.append(i)
        insert_ids.append(new_id)

    # A first insert by identity does not make its deterministic id free: a
    # RETIRED row may still own it, and reusing it puts two rows under one id.
    # The primary key would now refuse that outright, which is a better failure
    # than the baseline's — but a refusal is still a failed apply, so the check
    # stays and mints a fresh id instead.
    if deterministic:
        taken = {
            str(r[0])
            for r in conn.execute(
                "SELECT id FROM feature WHERE project_id = %s AND id = ANY(%s)",
                (project_id, [insert_ids[s] for s in deterministic]),
            ).fetchall()
        }
        for slot in deterministic:
            if insert_ids[slot] in taken:
                fresh = str(new_row_id())
                applied_ids[insert_pos[slot]] = fresh
                insert_ids[slot] = fresh

    if retire_refs:
        conn.execute(
            "UPDATE feature SET valid_to = %s, is_current = false "
            "WHERE project_id = %s AND is_current AND feature_type_id = %s "
            "AND source_id = %s AND source_record_ref = ANY(%s)",
            (now, project_id, ftype, src, retire_refs),
        )

    # COPY, not INSERT ... SELECT FROM unnest. Measured on the real 1,611,778
    # London sample points, four paired rounds alternating with the unnest
    # writer on a fresh clone each time: median 24.7% faster end to end
    # (worst round 19.7%, every round positive, 35-59 s saved per round), with
    # a byte-identical output digest in all eight runs. The saving is entirely
    # this statement — the relationship write does not move, because it is
    # bound by FK and index maintenance rather than transport.
    #
    # Not to be confused with the COPY prototype this project already
    # REJECTED: that one staged into a temp table and then ran the original
    # INSERT ... SELECT off it, paying for every row twice, and returned only
    # 13.28%. The gain here is from writing straight into the target relation.
    #
    # Text format on purpose. Binary was measured too and is SLOWER here
    # (11.9% vs 24.5% in the same harness): psycopg applies no cast rules in
    # binary mode, so geometry needs an EWKB header rewrite and every id needs
    # a real UUID object, and that per-row Python work costs more than the
    # narrower wire format saves. `SRID=<srid>;<hex>` is PostGIS's own text
    # input form, so the server parses it without a function call per row.
    #
    # Windowing is retained from the unnest path for the same reason it
    # existed there: peak memory at the conversion boundary should not scale
    # with the city.
    #
    # ...but ONLY when row-level security is inactive for this session, because
    # PostgreSQL refuses outright: "COPY FROM not supported with row-level
    # security. HINT: Use INSERT statements instead." The deployed application
    # runs as the table owner, and RLS is ENABLEd rather than FORCEd, so the
    # owner bypasses it and takes the fast path; the restricted runtime role
    # keeps the unnest writer. Two paths here are a PostgreSQL limitation, not
    # a preference — `analyze_project_partition` branches on the same predicate
    # for the same reason. The fallback is the original, already-certified
    # statement, so the restricted path is unchanged rather than newly written.
    srid = _layer_srid(conn, project_id, f.type_slug)
    rls_active = bool(
        conn.execute("SELECT row_security_active('feature'::regclass)").fetchone()[0]
    )
    for start in range(0, len(insert_pos), _WRITE_WINDOW):
        window = insert_pos[start : start + _WRITE_WINDOW]
        ids_window = insert_ids[start : start + _WRITE_WINDOW]
        if rls_active:
            # Batch-uniform values stay SQL scalars rather than becoming
            # repeated array columns — the same economy the baseline makes.
            conn.execute(
                "INSERT INTO feature (id, project_id, feature_type_id, "
                "type_slug, source_id, ingestion_run_id, geometry, name, "
                "source_record_ref, attributes_json, valid_from, valid_to, "
                "is_current, created_at) "
                "SELECT u.id, %s, %s, %s, %s, %s, "
                "ST_SetSRID(ST_GeomFromWKB(u.geometry), %s), %s, "
                "u.ref, u.attributes, %s, NULL, true, %s "
                "FROM unnest(%s::uuid[], %s::bytea[], %s::text[], %s::jsonb[]) "
                "AS u(id, geometry, ref, attributes)",
                (
                    project_id,
                    ftype,
                    f.type_slug,
                    src,
                    run_id,
                    srid,
                    f.name,
                    f.valid_from,
                    now,
                    ids_window,
                    [f.geometry_wkb[i] for i in window],
                    [refs[i] for i in window],
                    [Jsonb(f.attributes_json[i] or {}) for i in window],
                ),
            )
            continue
        with (
            conn.cursor() as cur,
            cur.copy(
                "COPY feature (id, project_id, feature_type_id, type_slug, "
                "source_id, ingestion_run_id, geometry, name, source_record_ref, "
                "attributes_json, valid_from, valid_to, is_current, created_at) "
                "FROM STDIN"
            ) as copy,
        ):
            for row_id, i in zip(ids_window, window, strict=True):
                copy.write_row(
                    (
                        row_id,
                        project_id,
                        ftype,
                        f.type_slug,
                        src,
                        run_id,
                        f"SRID={srid};{f.geometry_wkb[i].hex()}",
                        f.name,
                        refs[i],
                        Jsonb(f.attributes_json[i] or {}),
                        f.valid_from,
                        None,
                        True,
                        now,
                    )
                )

    if insert_pos:
        # Before the first row of any dependent table: their FK checks plan
        # against this partition and must see it populated.
        analyze_project_partition(conn, project_id, "feature")

    applied_rows: list[LiteRow] = []
    if batch.materialize_applied_rows:
        applied_rows = [
            LiteRow(
                id=applied_ids[i],
                feature_type_id=f.feature_type_id,
                type_slug=f.type_slug,
                source_id=f.source_id,
                ingestion_run_id=f.ingestion_run_id,
                geometry_wkb_hex=f.geometry_wkb[i].hex().upper(),
                name=f.name,
                source_record_ref=refs[i],
                attributes_json=f.attributes_json[i],
                valid_from=f.valid_from,
                created_at=now,
            )
            for i in range(n)
        ]
    return applied_ids, applied_rows, bool(insert_pos) or orphan_changed, retired_ids


def _apply_observations(
    conn: Any,
    project_id: Any,
    batch: ColumnarCuratedBatch,
    applied_ids: list[str],
    now: datetime,
) -> tuple[list[LiteRow], bool]:
    """Apply the batch's observations, writing only those that differ from the
    current row. Returns the applied rows in batch order and whether anything
    was written."""
    o = batch.observations
    if o is None or len(o) == 0:
        return [], False
    feature_ids = [applied_ids[int(i)] for i in o.feature_idx]
    _validate_features_current(conn, project_id, feature_ids, entity="observation")

    m = len(o)
    kept = _current_identical_observations(conn, project_id, o, feature_ids)
    changed = [i for i in range(m) if i not in kept]
    new_ids = {i: str(new_row_id()) for i in changed}
    if changed:
        changed_features = [feature_ids[i] for i in changed]
        # Retire the same-key current observations of the changed features in
        # ONE statement. The row path chunks a 1000-id IN list; `= ANY` needs
        # no chunk.
        conn.execute(
            "UPDATE observation SET valid_to = %s, is_current = false "
            "WHERE project_id = %s AND is_current AND attribute_key = %s "
            "AND feature_id = ANY(%s)",
            (now, project_id, o.attribute_key, sorted(set(changed_features))),
        )
    for start in range(0, len(changed), _WRITE_WINDOW):
        window = changed[start : start + _WRITE_WINDOW]
        conn.execute(
            "INSERT INTO observation (id, project_id, feature_id, source_id, "
            "ingestion_run_id, attribute_key, value_type, value_numeric, "
            "value_text, value_json, unit, quality_flag, confidence, "
            "valid_from, valid_to, is_current, created_at) "
            "SELECT u.id, %s, u.feature_id, %s, %s, %s, %s, u.value_numeric, "
            "NULL, NULL, %s, u.quality_flag, NULL, %s, NULL, true, %s "
            "FROM unnest(%s::uuid[], %s::uuid[], %s::double precision[], "
            "%s::quality_flag[]) "
            "AS u(id, feature_id, value_numeric, quality_flag)",
            (
                project_id,
                str(o.source_id),
                str(o.ingestion_run_id),
                o.attribute_key,
                o.value_type,
                o.unit,
                o.valid_from,
                now,
                [new_ids[i] for i in window],
                [feature_ids[i] for i in window],
                [o.value_numeric[i] for i in window],
                [o.quality_flag[i] for i in window],
            ),
        )
        if start == 0:
            # Before the first lineage row: its FK check plans against this
            # partition and must see it populated (analyze_project_partition).
            analyze_project_partition(conn, project_id, "observation")
        # Provenance to its satellite (migration 0010), windowed with its
        # parent. Empty lineage is not stored — the readers coalesce a missing
        # row to `{}`.
        window_lineage = [
            (new_ids[i], o.lineage_json[i]) for i in window if o.lineage_json[i]
        ]
        if window_lineage:
            conn.execute(
                "INSERT INTO observation_lineage "
                "(observation_id, project_id, lineage_json) "
                "SELECT u.id, %s, u.lineage_json "
                "FROM unnest(%s::uuid[], %s::jsonb[]) AS u(id, lineage_json)",
                (
                    project_id,
                    [oid for oid, _ in window_lineage],
                    [Jsonb(payload) for _, payload in window_lineage],
                ),
            )
    rows = []
    for i in range(m):
        stored = kept.get(i)
        rows.append(
            LiteRow(
                id=stored[0] if stored else new_ids[i],
                feature_id=feature_ids[i],
                source_id=o.source_id,
                ingestion_run_id=stored[1] if stored else o.ingestion_run_id,
                attribute_key=o.attribute_key,
                value_numeric=o.value_numeric[i],
                quality_flag=o.quality_flag[i],
                unit=o.unit,
                valid_from=stored[2] if stored else o.valid_from,
                created_at=stored[3] if stored else now,
            )
        )
    return rows, bool(changed)


def _current_identical_observations(
    conn: Any, project_id: Any, o: Any, feature_ids: list[str]
) -> dict[int, tuple[str, Any, Any, Any]]:
    """Batch index -> (id, ingestion_run_id, valid_from, created_at) of every
    current observation that already says exactly what the batch says: value,
    flag, unit, type, source and lineage. Rewriting one only re-stamped the run
    that last derived it, with a new row and a new lineage row each time."""
    kept: dict[int, tuple[str, Any, Any, Any]] = {}
    for start in range(0, len(feature_ids), _WRITE_WINDOW):
        stop = min(start + _WRITE_WINDOW, len(feature_ids))
        for idx, oid, run_id, valid_from, created_at in conn.execute(
            "SELECT u.idx, ob.id, ob.ingestion_run_id, ob.valid_from, ob.created_at "
            "FROM unnest(%s::uuid[], %s::double precision[], %s::quality_flag[], "
            "%s::jsonb[]) WITH ORDINALITY "
            "AS u(feature_id, value_numeric, quality_flag, lineage_json, idx) "
            "JOIN observation ob ON ob.project_id = %s AND ob.is_current "
            "AND ob.attribute_key = %s AND ob.feature_id = u.feature_id "
            "LEFT JOIN observation_lineage l "
            "ON l.project_id = ob.project_id AND l.observation_id = ob.id "
            "WHERE ob.source_id = %s AND ob.value_type = %s "
            "AND ob.value_numeric IS NOT DISTINCT FROM u.value_numeric "
            "AND ob.value_text IS NULL AND ob.value_json IS NULL "
            "AND ob.unit IS NOT DISTINCT FROM %s "
            "AND ob.quality_flag IS NOT DISTINCT FROM u.quality_flag "
            "AND ob.confidence IS NULL "
            "AND coalesce(l.lineage_json, '{}'::jsonb) "
            "  = coalesce(u.lineage_json, '{}'::jsonb)",
            (
                feature_ids[start:stop],
                [o.value_numeric[i] for i in range(start, stop)],
                [o.quality_flag[i] for i in range(start, stop)],
                [Jsonb(o.lineage_json[i] or {}) for i in range(start, stop)],
                project_id,
                o.attribute_key,
                str(o.source_id),
                o.value_type,
                o.unit,
            ),
        ).fetchall():
            kept[start + int(idx) - 1] = (str(oid), run_id, valid_from, created_at)
    return kept


def _apply_relationships(
    project_backend: Any,
    conn: Any,
    project_id: Any,
    batch: ColumnarCuratedBatch,
    applied_ids: list[str],
    now: datetime,
) -> tuple[list[LiteRow], bool]:
    """Apply the batch's containment edges, writing only those not already
    current. Returns the applied rows in batch order (none when the batch opted
    out of them) and whether anything was written."""
    r = batch.relationships
    if r is None or len(r) == 0:
        return [], False
    kind = r.relationship_kind
    all_parents = [str(p) for p in r.parent_ids]
    all_children = [applied_ids[int(i)] for i in r.child_idx]

    _validate_features_current(
        conn, project_id, all_parents + all_children, entity="feature_relationship"
    )

    # The columnar loaders emit the containment FAST case: children are this
    # batch's fresh features and never parents. Guarded rather than silently
    # mis-handled, exactly as the baseline guards it.
    if set(all_children) & set(all_parents):
        raise ValueError(
            "columnar relationship apply supports the containment fast case "
            "only (no intra-batch parent/child chains); use the row path."
        )

    kept = _current_identical_edges(conn, project_id, kind, all_parents, all_children)
    changed = [i for i in range(len(all_children)) if i not in kept]
    parents = [all_parents[i] for i in changed]
    children = [all_children[i] for i in changed]

    # A cycle is impossible when none of the proposed children is currently a
    # parent — the normal grid→sample-point shape — so the expensive walk only
    # runs when that is not true. An edge that is already current closes no
    # new cycle, so only the changed ones are checked.
    child_is_parent = (
        bool(children)
        and conn.execute(
            "SELECT EXISTS (SELECT 1 FROM feature_relationship "
            "WHERE project_id = %s AND is_current AND scenario_id IS NULL "
            "AND relationship_kind = %s AND parent_feature_id = ANY(%s))",
            (project_id, kind, children),
        ).fetchone()[0]
    )
    if child_is_parent:
        # parent -> child closes a cycle iff child is already an ancestor of
        # parent, so walk UP from the distinct parents: one short chain each,
        # since containment allows one parent per child. Walking down from the
        # children instead visits every existing descendant, which on London's
        # grid re-apply (1.6M sample points under the reused cells) ran for
        # over an hour. UNION rather than UNION ALL also guarantees termination
        # if legacy data already holds a cycle.
        ancestors = {
            (str(start), str(node))
            for start, node in conn.execute(
                "WITH RECURSIVE up(start_id, node_id) AS ("
                "  SELECT p, p FROM unnest(%s::uuid[]) AS t(p) "
                "  UNION "
                "  SELECT u.start_id, rel.parent_feature_id FROM up u "
                "  JOIN feature_relationship rel ON rel.child_feature_id = u.node_id "
                "  WHERE rel.project_id = %s AND rel.is_current "
                "  AND rel.scenario_id IS NULL AND rel.relationship_kind = %s"
                ") SELECT start_id, node_id FROM up WHERE start_id <> node_id",
                (list(set(parents)), project_id, kind),
            ).fetchall()
        }
        for parent, child in zip(parents, children, strict=True):
            if (parent, child) in ancestors:
                raise CycleDetectedError(
                    "containment cycle would be created",
                    context={"parent": parent, "child": child},
                )

    if children:
        # One-parent-per-child retire.
        conn.execute(
            "UPDATE feature_relationship SET valid_to = %s, is_current = false "
            "WHERE project_id = %s AND is_current AND scenario_id IS NULL "
            "AND relationship_kind = %s AND child_feature_id = ANY(%s)",
            (now, project_id, kind, children),
        )

    m = len(children)
    run_id = str(r.derived_from_ingestion_run_id)
    materialize = batch.materialize_applied_rows
    # When the caller has opted out of applied rows, the ids are never seen, so
    # the database mints them and no list of m uuids is built in Python. That
    # opt-out exists for terminal layers like sample_point, where rebuilding
    # millions of objects right after a bulk insert is the cost being avoided.
    new_ids = [str(new_row_id()) for _ in range(m)] if materialize else []

    for start in range(0, m, _WRITE_WINDOW):
        stop = min(start + _WRITE_WINDOW, m)
        id_expr = "u.id" if materialize else "gen_random_uuid()"
        conn.execute(
            "INSERT INTO feature_relationship (id, project_id, parent_feature_id, "  # noqa: S608 - id_expr is one of two literals
            "child_feature_id, relationship_kind, relationship_metric, distance_m, "
            "derived_from_ingestion_run_id, scenario_id, is_removal, metadata_json, "
            "valid_from, valid_to, is_current, created_at) "
            f"SELECT {id_expr}, %s, u.parent, u.child, %s, NULL, NULL, %s, NULL, "
            "false, '{}'::jsonb, %s, NULL, true, %s "
            "FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[]) AS u(id, parent, child)",
            (
                project_id,
                kind,
                run_id,
                r.valid_from,
                now,
                new_ids[start:stop] if materialize else [None] * (stop - start),
                parents[start:stop],
                children[start:stop],
            ),
        )
    if not materialize:
        return [], bool(changed)
    new_id_of = dict(zip(changed, new_ids, strict=True))
    rows = []
    for i in range(len(all_children)):
        stored = kept.get(i)
        rows.append(
            LiteRow(
                id=stored[0] if stored else new_id_of[i],
                parent_feature_id=all_parents[i],
                child_feature_id=all_children[i],
                relationship_kind=kind,
                derived_from_ingestion_run_id=(
                    stored[1] if stored else r.derived_from_ingestion_run_id
                ),
                valid_from=stored[2] if stored else r.valid_from,
                created_at=stored[3] if stored else now,
            )
        )
    return rows, bool(changed)


def _current_identical_edges(
    conn: Any, project_id: Any, kind: str, parents: list[str], children: list[str]
) -> dict[int, tuple[str, Any, Any, Any]]:
    """Batch index -> (id, derived_from_ingestion_run_id, valid_from,
    created_at) of every proposed edge that is already current, exactly as the
    columnar path would write it. Found through the current-containment unique
    index on the child."""
    kept: dict[int, tuple[str, Any, Any, Any]] = {}
    for start in range(0, len(children), _WRITE_WINDOW):
        stop = min(start + _WRITE_WINDOW, len(children))
        for idx, rid, run_id, valid_from, created_at in conn.execute(
            "SELECT u.idx, rel.id, rel.derived_from_ingestion_run_id, "
            "rel.valid_from, rel.created_at "
            "FROM unnest(%s::uuid[], %s::uuid[]) WITH ORDINALITY "
            "AS u(parent, child, idx) "
            "JOIN feature_relationship rel ON rel.project_id = %s "
            "AND rel.is_current AND rel.scenario_id IS NULL "
            "AND rel.relationship_kind = %s AND rel.child_feature_id = u.child "
            "WHERE rel.parent_feature_id = u.parent "
            "AND rel.relationship_metric IS NULL AND rel.distance_m IS NULL "
            "AND NOT rel.is_removal AND rel.metadata_json = '{}'::jsonb",
            (parents[start:stop], children[start:stop], project_id, kind),
        ).fetchall():
            kept[start + int(idx) - 1] = (str(rid), run_id, valid_from, created_at)
    return kept


def _validate_features_current(
    conn: Any, project_id: Any, ids: list[str], *, entity: str
) -> None:
    """Both counts in one scan, without concatenating the endpoint columns into
    a third multi-million-element Python list on the caller's side."""
    if not ids:
        return
    missing, inactive = conn.execute(
        "WITH endpoints AS (SELECT DISTINCT unnest(%s::uuid[]) AS id) "
        "SELECT count(*) FILTER (WHERE f.id IS NULL), "
        "       count(*) FILTER (WHERE f.id IS NOT NULL AND NOT f.is_current) "
        "FROM endpoints e LEFT JOIN feature f "
        "  ON f.id = e.id AND f.project_id = %s",
        (ids, project_id),
    ).fetchone()
    if missing:
        raise ValueError(
            f"{entity}: {missing} referenced feature id(s) do not exist in "
            "curated.feature"
        )
    if inactive:
        raise ValueError(
            f"{entity}: {inactive} referenced feature id(s) are not current"
        )


__all__ = ["apply_columnar_batch"]
