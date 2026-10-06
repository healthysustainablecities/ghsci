"""Columnar curated-batch apply — plan P5 storage fast path.

Consumes a ``ColumnarCuratedBatch`` (the metro-scale loaders' emit form)
without ever materializing per-row pydantic writes, preserving the row path's
semantics exactly:

- feature identity handling (duplicate-identity rejection, no-op preserve,
  retire-then-insert with a fresh id, run-scoped orphan retirement) mirrors
  ``feature.bulk_insert_features``;
- observation/relationship handling mirrors the single-kind containment fast
  case of their bulk repos (the only shape the columnar loaders emit);
- everything runs in ONE ``atomic`` transaction like
  ``apply_curated_write_batch``.

Metro-scale differences from the row path, deliberate:

- membership predicates (FK validation, retire-by-ids) run against Arrow-
  registered relations instead of bound ``IN`` lists — the row-value binder
  pathology documented in ``feature.py`` starts far below 1.5 M ids;
- when requested, ``applied`` rows are built from the write-side columns as
  lightweight slotted objects — no re-SELECT of every inserted row and no
  per-row pydantic. Terminal metro layers opt out of reconstruction entirely;
- existing-feature reconciliation streams bounded database result windows and
  retains only aligned ids/booleans, never a city-scale row dictionary.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from ghsci.loaders.columnar import ColumnarCuratedBatch, LiteRow
from ghsci.storage.duckdb._shared import bulk_insert_arrow, retire_current_by_ids
from ghsci.storage.duckdb.input_generation import (
    GenerationTerm,
    bump_generations,
    feature_term,
    observation_term,
    relationship_term,
)
from ghsci.storage.duckdb.transactions import atomic
from ghsci.storage.ids import new_row_id

_ARROW_WRITE_BATCH_ROWS = 100_000


def _register_ids(con: Any, name: str, ids: list[str]) -> None:
    import pyarrow as pa

    con.register(name, pa.table({"id": ids}))


def _taken_feature_ids(con: Any, ids: list[str]) -> set[str]:
    """Which of ``ids`` already own a row in ``curated.feature``, current or
    retired. A retired row keeps its id forever — id-keyed FKs point at rows,
    so an id may never be issued twice."""
    if not ids:
        return set()
    _register_ids(con, "_col_id_taken", list(set(ids)))
    try:
        rows = con.execute(
            "SELECT i.id FROM _col_id_taken i "
            "JOIN curated.feature f ON f.id = CAST(i.id AS UUID)"
        ).fetchall()
    finally:
        con.unregister("_col_id_taken")
    return {str(row[0]) for row in rows}


def _validate_feature_ids_current_bulk(con: Any, ids: list[str], entity: str) -> None:
    """Arrow-registered current-FK check (the ``IN``-list variant in
    ``_shared`` is unbounded and metro batches exceed sane bind sizes)."""
    if not ids:
        return
    unique = list(set(ids))
    _register_ids(con, "_col_fk_ids", unique)
    try:
        missing = con.execute(
            "SELECT count(*) FROM _col_fk_ids i "
            "LEFT JOIN curated.feature f ON f.id = CAST(i.id AS UUID) "
            "WHERE f.id IS NULL"
        ).fetchone()[0]
        inactive = con.execute(
            "SELECT count(*) FROM _col_fk_ids i "
            "JOIN curated.feature f ON f.id = CAST(i.id AS UUID) "
            "WHERE f.is_current = FALSE"
        ).fetchone()[0]
    finally:
        con.unregister("_col_fk_ids")
    if missing:
        raise ValueError(
            f"{entity}: {missing} referenced feature id(s) do not exist in "
            "curated.feature"
        )
    if inactive:
        raise ValueError(
            f"{entity}: {inactive} referenced feature id(s) are not current"
        )


def _retire_dependents_of_retired_features(
    con: Any, retired_ids: list[str], now: datetime
) -> list[GenerationTerm]:
    """Retire current observations and relationships referencing features this
    batch just retired. Scoped: cost follows the batch, not project history.

    Returns the generation terms those retirements move. The caller bumps them: rows
    that stop being current are a change like any other, and the batch's own terms do
    not name them (the region loader retires a region, and with it the grid's
    ``spatial_containment`` edges, which are the grid loader's relationship scope). An
    unbumped retirement left every digest of those edges unchanged, so a loader whose
    manifest recorded them was rehydrated over edges that no longer existed."""
    if not retired_ids:
        return []
    _register_ids(con, "_retired_feat_ids", retired_ids)
    try:
        # Read BEFORE the updates: afterwards the rows no longer match.
        moved: list[GenerationTerm] = [
            observation_term(type_slug, attribute_key)
            for type_slug, attribute_key in con.execute(
                "SELECT DISTINCT f.type_slug, o.attribute_key "
                "FROM curated.observation o "
                "JOIN curated.feature f ON f.id = o.feature_id "
                "WHERE o.is_current = TRUE AND o.feature_id IN "
                "(SELECT CAST(id AS UUID) FROM _retired_feat_ids)"
            ).fetchall()
        ]
        moved += [
            relationship_term(child_type_slug, kind)
            for child_type_slug, kind in con.execute(
                "SELECT DISTINCT cf.type_slug, r.relationship_kind "
                "FROM curated.feature_relationship r "
                "JOIN curated.feature cf ON cf.id = r.child_feature_id "
                "WHERE r.is_current = TRUE AND r.scenario_id IS NULL AND ("
                " r.parent_feature_id IN "
                "  (SELECT CAST(id AS UUID) FROM _retired_feat_ids)"
                " OR r.child_feature_id IN "
                "  (SELECT CAST(id AS UUID) FROM _retired_feat_ids))"
            ).fetchall()
        ]
        con.execute(
            "UPDATE curated.observation SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND feature_id IN "
            "(SELECT CAST(id AS UUID) FROM _retired_feat_ids)",
            [now],
        )
        con.execute(
            "UPDATE curated.feature_relationship "
            "SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND scenario_id IS NULL AND ("
            " parent_feature_id IN (SELECT CAST(id AS UUID) FROM _retired_feat_ids)"
            " OR child_feature_id IN (SELECT CAST(id AS UUID) FROM _retired_feat_ids)"
            ")",
            [now],
        )
    finally:
        con.unregister("_retired_feat_ids")
    return moved


def apply_columnar_batch(con: Any, batch: ColumnarCuratedBatch) -> dict[str, list[Any]]:
    """Apply the columnar batch atomically; return applied lite rows."""
    now = datetime.now(UTC)
    with atomic(con):
        applied_ids, applied_features, features_changed, retired_ids = _apply_features(
            con, batch, now
        )
        # Same inter-repo hygiene ordering as the row path — but scoped to the
        # features THIS batch retired. The former whole-database anti-joins
        # made every apply's cost grow with project history rather than batch
        # size; within one transaction the only rows they could ever catch are
        # this batch's own retirements (earlier applies swept their own, and
        # the startup reconcile audits the residue).
        dependent_terms = _retire_dependents_of_retired_features(con, retired_ids, now)
        applied_obs, observations_changed = _apply_observations(
            con, batch, applied_ids, now
        )
        applied_rels, relationships_changed = _apply_relationships(
            con, batch, applied_ids, now
        )
        # A generation moves only when its rows did: an unchanged re-apply must
        # leave the indicators' reuse keys alone.
        generation_terms: list[GenerationTerm] = list(dependent_terms)
        if features_changed:
            generation_terms.append(feature_term(batch.features.type_slug))
        if observations_changed:
            assert batch.observations is not None
            generation_terms.append(
                observation_term(
                    batch.features.type_slug, batch.observations.attribute_key
                )
            )
        if relationships_changed:
            assert batch.relationships is not None
            generation_terms.append(
                relationship_term(
                    batch.features.type_slug, batch.relationships.relationship_kind
                )
            )
        bump_generations(con, generation_terms)
    return {
        "features": applied_features,
        "observations": applied_obs,
        "relationships": applied_rels,
    }


def _apply_features(
    con: Any, batch: ColumnarCuratedBatch, now: datetime
) -> tuple[list[str], list[LiteRow], bool, list[str]]:
    f = batch.features
    n = len(f)
    ftype = str(f.feature_type_id)
    src = str(f.source_id)
    run_id = str(f.ingestion_run_id)

    refs = f.source_record_ref
    import pyarrow as pa

    # One registered Arrow relation replaces both the Python duplicate dict and
    # hundreds of 5k-element ``IN`` queries at metro scale.  DuckDB performs the
    # identity work as a set operation and scans curated.feature once.
    con.register(
        "_feat_input_refs",
        pa.table({"row_idx": range(n), "source_record_ref": refs}),
    )
    orphan_changed = False
    try:
        duplicate = con.execute(
            "SELECT source_record_ref, min(row_idx), max(row_idx) "
            "FROM _feat_input_refs GROUP BY source_record_ref "
            "HAVING count(*) > 1 ORDER BY min(row_idx) LIMIT 1"
        ).fetchone()
        if duplicate is not None:
            from ghsci.storage.errors import PreconditionFailedError

            raise PreconditionFailedError(
                "FeatureWrite batch has duplicate identity tuples: "
                f"writes #{duplicate[1]} and #{duplicate[2]} share "
                f"(feature_type_id={ftype!r}, source_id={src!r}, "
                f"source_record_ref={duplicate[0]!r})",
            )

        existing_ids: list[str | None] = [None] * n
        unchanged: list[bool] = [False] * n
        cursor = con.execute(
            "SELECT i.row_idx, f.id, f.type_slug, f.name, f.attributes_json, "
            "ST_AsWKB(f.geometry) "
            "FROM curated.feature f JOIN _feat_input_refs i USING "
            "(source_record_ref) WHERE f.is_current = TRUE "
            "AND f.feature_type_id = ? AND f.source_id = ? "
            "ORDER BY i.row_idx",
            [ftype, src],
        )
        while rows := cursor.fetchmany(_ARROW_WRITE_BATCH_ROWS):
            for row_idx, existing_id, type_slug, name, attrs_json, geometry in rows:
                i = int(row_idx)
                existing_ids[i] = str(existing_id)
                unchanged[i] = (
                    type_slug == f.type_slug
                    and name == f.name
                    and json.loads(attrs_json or "{}") == (f.attributes_json[i] or {})
                    and bytes(geometry) == f.geometry_wkb[i]
                )

        # Run-scoped orphan retirement uses the same registered relation; no
        # second deduplicated Python list or Arrow table is allocated.
        # RETURNING collects the retired ids so the dependent-row sweeps stay
        # scoped to this batch instead of anti-joining the whole project.
        orphan_rows = con.execute(
            "UPDATE curated.feature SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND feature_type_id = ? AND source_id = ? "
            "AND source_record_ref NOT IN "
            "(SELECT source_record_ref FROM _feat_input_refs) "
            "AND ingestion_run_id::VARCHAR <> ? "
            "RETURNING id",
            [now, ftype, src, run_id],
        ).fetchall()
        retired_ids = [str(row[0]) for row in orphan_rows]
        orphan_changed = bool(retired_ids)
    finally:
        con.unregister("_feat_input_refs")

    applied_ids: list[str] = []
    applied_rows: list[LiteRow] = []
    insert_pos: list[int] = []
    insert_ids: list[str] = []
    retire_refs: list[str] = []
    deterministic_slots: list[int] = []

    for i in range(n):
        existing_id = existing_ids[i]
        if existing_id is not None and unchanged[i]:
            applied_ids.append(existing_id)  # branch 1: no-op
            continue
        if existing_id is not None:
            retire_refs.append(refs[i])  # branch 3: retire + fresh id
            retired_ids.append(existing_id)
            new_id = str(new_row_id())
        else:
            new_id = str(f.ids[i])  # branch 2: first insert
            deterministic_slots.append(len(insert_ids))
        applied_ids.append(new_id)
        insert_pos.append(i)
        insert_ids.append(new_id)

    # Branch 2 is a first insert BY IDENTITY, which does not make its
    # deterministic id free: a RETIRED row may still own it (inserted
    # deterministically, retired by branch 3 for a content change, then that
    # successor retired too when the feature left its source). Reusing it puts
    # two rows under one id, and every id-keyed FK check then reads the retired
    # twin — the "N referenced feature id(s) are not current" failure a
    # re-apply hits. Mint a fresh id, exactly as branch 3 does.
    if deterministic_slots:
        taken = _taken_feature_ids(con, [insert_ids[s] for s in deterministic_slots])
        for slot in deterministic_slots:
            if insert_ids[slot] in taken:
                fresh = str(new_row_id())
                applied_ids[insert_pos[slot]] = fresh
                insert_ids[slot] = fresh

    if retire_refs:
        retire_current_by_ids(
            con,
            table="curated.feature",
            id_column="source_record_ref",
            ids=retire_refs,
            now=now,
            extra_predicate="AND feature_type_id = ? AND source_id = ?",
            extra_params=[ftype, src],
        )

    if insert_pos:
        # Materialize JSON and Arrow buffers in bounded windows.  The input may
        # expose lazy typed attributes, so peak memory is independent of city
        # row count for this conversion and insert boundary.
        for start in range(0, len(insert_pos), _ARROW_WRITE_BATCH_ROWS):
            stop = min(start + _ARROW_WRITE_BATCH_ROWS, len(insert_pos))
            positions = insert_pos[start:stop]
            con.register(
                "_feat_bulk_insert",
                pa.table(
                    {
                        "id": insert_ids[start:stop],
                        "geometry_wkb": [f.geometry_wkb[i] for i in positions],
                        "source_record_ref": [refs[i] for i in positions],
                        "attributes_json": [
                            json.dumps(f.attributes_json[i] or {}) for i in positions
                        ],
                    }
                ),
            )
            try:
                # Batch-uniform values stay SQL scalars rather than becoming
                # seven repeated Python/Arrow columns.
                con.execute(
                    "INSERT INTO curated.feature ("
                    " id, feature_type_id, type_slug, source_id, ingestion_run_id, "
                    " geometry, name, source_record_ref, attributes_json, "
                    " valid_from, valid_to, is_current, created_at) "
                    "SELECT CAST(id AS UUID), CAST(? AS UUID), ?, CAST(? AS UUID), "
                    " CAST(? AS UUID), ST_GeomFromWKB(geometry_wkb), ?, "
                    " source_record_ref, attributes_json, ?, NULL, TRUE, ? "
                    "FROM _feat_bulk_insert",
                    [ftype, f.type_slug, src, run_id, f.name, f.valid_from, now],
                )
            finally:
                con.unregister("_feat_bulk_insert")

    if batch.materialize_applied_rows:
        for i in range(n):
            applied_rows.append(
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
            )
    return applied_ids, applied_rows, bool(insert_pos) or orphan_changed, retired_ids


def _apply_observations(
    con: Any, batch: ColumnarCuratedBatch, applied_ids: list[str], now: datetime
) -> tuple[list[LiteRow], bool]:
    """Apply the batch's observations, writing only those that differ from the
    current row. Returns the applied rows in batch order and whether anything
    was written."""
    o = batch.observations
    if o is None or len(o) == 0:
        return [], False
    feature_ids = [applied_ids[int(i)] for i in o.feature_idx]
    _validate_feature_ids_current_bulk(con, feature_ids, entity="observation")

    m = len(o)
    lineage = [json.dumps(d or {}) for d in o.lineage_json]
    kept = _current_identical_observations(con, o, feature_ids, lineage)
    changed = [i for i in range(m) if i not in kept]
    new_ids = {i: str(new_row_id()) for i in changed}
    if changed:
        # Retire the changed features' current same-key observations in ONE
        # registered anti-join UPDATE (the row path chunks 1000-id IN lists).
        _register_ids(con, "_col_obs_feat", list({feature_ids[i] for i in changed}))
        try:
            con.execute(
                "UPDATE curated.observation SET valid_to = ?, is_current = FALSE "
                "WHERE is_current = TRUE AND attribute_key = ? "
                "AND feature_id::VARCHAR IN (SELECT id FROM _col_obs_feat)",
                [now, o.attribute_key],
            )
        finally:
            con.unregister("_col_obs_feat")

        n = len(changed)
        src = str(o.source_id)
        run_id = str(o.ingestion_run_id)
        bulk_insert_arrow(
            con,
            relation="_obs_bulk_insert",
            columns={
                "id": [new_ids[i] for i in changed],
                "feature_id": [feature_ids[i] for i in changed],
                "source_id": [src] * n,
                "ingestion_run_id": [run_id] * n,
                "attribute_key": [o.attribute_key] * n,
                "value_type": [o.value_type] * n,
                "value_numeric": [o.value_numeric[i] for i in changed],
                "value_text": [None] * n,
                "value_json": [None] * n,
                "unit": [o.unit] * n,
                "quality_flag": [o.quality_flag[i] for i in changed],
                "confidence": [None] * n,
                "valid_from": [o.valid_from] * n,
                "valid_to": [None] * n,
                "is_current": [True] * n,
                "created_at": [now] * n,
            },
            insert_sql=(
                "INSERT INTO curated.observation ("
                " id, feature_id, source_id, ingestion_run_id, attribute_key, "
                " value_type, value_numeric, value_text, value_json, unit, "
                " quality_flag, confidence, valid_from, valid_to, "
                " is_current, created_at) "
                "SELECT id, feature_id, source_id, ingestion_run_id, attribute_key, "
                " value_type, value_numeric, value_text, value_json, unit, "
                " quality_flag, confidence, valid_from, valid_to, "
                " is_current, created_at "
                "FROM _obs_bulk_insert"
            ),
        )
        # Provenance to its satellite (migration 0015), same rule as the row
        # path in storage/duckdb/observation.py: empty lineage is not stored,
        # because the readers coalesce a missing row to `{}`.
        lineage_pairs = [(new_ids[i], lineage[i]) for i in changed if o.lineage_json[i]]
        if lineage_pairs:
            bulk_insert_arrow(
                con,
                relation="_col_obs_lineage",
                columns={
                    "observation_id": [oid for oid, _ in lineage_pairs],
                    "lineage_json": [payload for _, payload in lineage_pairs],
                },
                insert_sql=(
                    "INSERT INTO curated.observation_lineage "
                    "(observation_id, lineage_json) "
                    "SELECT observation_id, lineage_json FROM _col_obs_lineage"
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
    con: Any, o: Any, feature_ids: list[str], lineage: list[str]
) -> dict[int, tuple[str, Any, Any, Any]]:
    """Batch index -> (id, ingestion_run_id, valid_from, created_at) of every
    current observation that already says exactly what the batch says: value,
    flag, unit, type, source and lineage. Rewriting one only re-stamped the run
    that last derived it, with a new row and a new lineage row each time.
    Lineage compares as the text the writer stores, so a key order that differs
    re-issues the row, which is the safe direction."""
    import pyarrow as pa

    con.register(
        "_col_obs_cmp",
        pa.table(
            {
                "idx": list(range(len(feature_ids))),
                "feature_id": feature_ids,
                "value_numeric": pa.array(o.value_numeric, type=pa.float64()),
                "quality_flag": o.quality_flag,
                "lineage_json": lineage,
            }
        ),
    )
    try:
        rows = con.execute(
            "SELECT c.idx, CAST(ob.id AS VARCHAR), "
            "CAST(ob.ingestion_run_id AS VARCHAR), ob.valid_from, ob.created_at "
            "FROM _col_obs_cmp c JOIN curated.observation ob "
            "ON ob.is_current = TRUE AND ob.attribute_key = ? "
            "AND ob.feature_id = CAST(c.feature_id AS UUID) "
            "LEFT JOIN curated.observation_lineage l ON l.observation_id = ob.id "
            "WHERE CAST(ob.source_id AS VARCHAR) = ? AND ob.value_type = ? "
            "AND ob.value_numeric IS NOT DISTINCT FROM c.value_numeric "
            "AND ob.value_text IS NULL AND ob.value_json IS NULL "
            "AND ob.unit IS NOT DISTINCT FROM ? "
            "AND ob.quality_flag IS NOT DISTINCT FROM c.quality_flag "
            "AND ob.confidence IS NULL "
            "AND coalesce(CAST(l.lineage_json AS VARCHAR), '{}') = c.lineage_json",
            [o.attribute_key, str(o.source_id), o.value_type, o.unit],
        ).fetchall()
    finally:
        con.unregister("_col_obs_cmp")
    return {int(idx): (oid, run_id, vf, ca) for idx, oid, run_id, vf, ca in rows}


def _apply_relationships(
    con: Any, batch: ColumnarCuratedBatch, applied_ids: list[str], now: datetime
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

    import pyarrow as pa

    # Validate both endpoint columns without concatenating them into a third
    # multi-million-element Python list.
    con.register(
        "_col_rel_endpoints",
        pa.table({"parent_id": all_parents, "child_id": all_children}),
    )
    try:
        endpoint_status = con.execute(
            "WITH endpoints AS ("
            " SELECT parent_id AS id FROM _col_rel_endpoints UNION "
            " SELECT child_id AS id FROM _col_rel_endpoints"
            ") SELECT "
            " count(*) FILTER (WHERE f.id IS NULL), "
            " count(*) FILTER (WHERE f.id IS NOT NULL AND NOT f.is_current) "
            "FROM endpoints e LEFT JOIN curated.feature f "
            "ON f.id = CAST(e.id AS UUID)"
        ).fetchone()
    finally:
        con.unregister("_col_rel_endpoints")
    if endpoint_status[0]:
        raise ValueError(
            "feature_relationship: "
            f"{endpoint_status[0]} referenced feature id(s) do not exist in "
            "curated.feature"
        )
    if endpoint_status[1]:
        raise ValueError(
            "feature_relationship: "
            f"{endpoint_status[1]} referenced feature id(s) are not current"
        )

    # The columnar loaders emit the containment fast case: children are this
    # batch's fresh features and never parents. Guard the assumption rather
    # than silently mis-handling an intra-batch chain.
    if set(all_children) & set(all_parents):
        raise ValueError(
            "columnar relationship apply supports the containment fast case "
            "only (no intra-batch parent/child chains); use the row path."
        )

    kept = _current_identical_edges(con, kind, all_parents, all_children)
    changed = [i for i in range(len(all_children)) if i not in kept]
    parents = [all_parents[i] for i in changed]
    children = [all_children[i] for i in changed]

    # A cycle is impossible when none of the proposed children is currently a
    # parent.  This is the normal grid->sample-point shape and avoids loading
    # the complete containment graph into a Python dict.  Preserve the general
    # safety check as a rare fallback for non-terminal columnar children. An
    # edge that is already current closes no new cycle, so only the changed
    # ones are checked.
    _register_ids(con, "_col_rel_candidate_children", children)
    try:
        child_is_parent = (
            bool(children)
            and con.execute(
                "SELECT EXISTS (SELECT 1 FROM curated.feature_relationship r "
                "JOIN _col_rel_candidate_children c "
                "ON r.parent_feature_id::VARCHAR = c.id "
                "WHERE r.is_current = TRUE AND r.scenario_id IS NULL "
                "AND r.relationship_kind = ?)",
                [kind],
            ).fetchone()[0]
        )
    finally:
        con.unregister("_col_rel_candidate_children")
    if child_is_parent:
        # parent -> child closes a cycle iff child is already an ancestor of
        # parent, so walk UP from the distinct parents: one short chain each,
        # since containment allows one parent per child. Walking down from the
        # children instead visits every existing descendant (a grid re-apply
        # walked every sample point). UNION (not UNION ALL) also guarantees
        # termination if corrupt legacy data already contains a cycle.
        _register_ids(con, "_col_rel_cycle_parents", list(set(parents)))
        try:
            ancestors = {
                (str(start), str(node))
                for start, node in con.execute(
                    "WITH RECURSIVE up(start_id, node_id) AS ("
                    " SELECT CAST(id AS UUID), CAST(id AS UUID) "
                    " FROM _col_rel_cycle_parents "
                    " UNION "
                    " SELECT u.start_id, r.parent_feature_id "
                    " FROM up u JOIN curated.feature_relationship r "
                    " ON r.child_feature_id = u.node_id "
                    " WHERE r.is_current = TRUE AND r.scenario_id IS NULL "
                    " AND r.relationship_kind = ?"
                    ") SELECT start_id, node_id FROM up WHERE start_id <> node_id",
                    [kind],
                ).fetchall()
            }
        finally:
            con.unregister("_col_rel_cycle_parents")
        for parent, child in zip(parents, children, strict=True):
            if (parent, child) in ancestors:
                from ghsci.storage.errors import CycleDetectedError

                raise CycleDetectedError(
                    "containment cycle would be created",
                    context={"parent": parent, "child": child},
                )

    if not children:
        return _edge_rows(batch, kind, all_parents, all_children, kept, {}, now), False

    # One-parent-per-child retire, registered anti-join form.
    _register_ids(con, "_col_rel_children", children)
    try:
        con.execute(
            "UPDATE curated.feature_relationship "
            "SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ? "
            "AND child_feature_id::VARCHAR IN "
            "(SELECT id FROM _col_rel_children)",
            [now, kind],
        )
    finally:
        con.unregister("_col_rel_children")

    m = len(children)
    run_id = str(r.derived_from_ingestion_run_id)
    if not batch.materialize_applied_rows:
        con.register(
            "_rel_bulk_edges",
            pa.table(
                {
                    "parent_feature_id": parents,
                    "child_feature_id": children,
                }
            ),
        )
        try:
            con.execute(
                "INSERT INTO curated.feature_relationship ("
                " id, parent_feature_id, child_feature_id, relationship_kind, "
                " relationship_metric, distance_m, derived_from_ingestion_run_id, "
                " scenario_id, is_removal, metadata_json, valid_from, valid_to, "
                " is_current, created_at) "
                "SELECT uuid(), CAST(parent_feature_id AS UUID), "
                " CAST(child_feature_id AS UUID), ?, NULL, NULL, CAST(? AS UUID), "
                " NULL, FALSE, '{}', ?, NULL, TRUE, ? FROM _rel_bulk_edges",
                [kind, run_id, r.valid_from, now],
            )
        finally:
            con.unregister("_rel_bulk_edges")
        return [], True

    new_ids = [str(new_row_id()) for _ in range(m)]
    bulk_insert_arrow(
        con,
        relation="_rel_bulk_insert",
        columns={
            "id": new_ids,
            "parent_feature_id": parents,
            "child_feature_id": children,
            "relationship_kind": [kind] * m,
            "relationship_metric": [None] * m,
            "distance_m": [None] * m,
            "derived_from_ingestion_run_id": [run_id] * m,
            "scenario_id": [None] * m,
            "is_removal": [False] * m,
            "metadata_json": ["{}"] * m,
            "valid_from": [r.valid_from] * m,
            "valid_to": [None] * m,
            "is_current": [True] * m,
            "created_at": [now] * m,
        },
        insert_sql=(
            "INSERT INTO curated.feature_relationship ("
            " id, parent_feature_id, child_feature_id, relationship_kind, "
            " relationship_metric, distance_m, derived_from_ingestion_run_id, "
            " scenario_id, is_removal, metadata_json, valid_from, valid_to, "
            " is_current, created_at) "
            "SELECT id, parent_feature_id, child_feature_id, relationship_kind, "
            " relationship_metric, distance_m, derived_from_ingestion_run_id, "
            " scenario_id, is_removal, metadata_json, valid_from, valid_to, "
            " is_current, created_at "
            "FROM _rel_bulk_insert"
        ),
    )
    new_id_of = dict(zip(changed, new_ids, strict=True))
    return _edge_rows(
        batch, kind, all_parents, all_children, kept, new_id_of, now
    ), True


def _edge_rows(
    batch: ColumnarCuratedBatch,
    kind: str,
    parents: list[str],
    children: list[str],
    kept: dict[int, tuple[str, Any, Any, Any]],
    new_id_of: dict[int, str],
    now: datetime,
) -> list[LiteRow]:
    """Applied rows in batch order: kept edges under their stored identity,
    new ones under theirs. None when the batch opted out of applied rows."""
    if not batch.materialize_applied_rows:
        return []
    r = batch.relationships
    assert r is not None
    rows = []
    for i in range(len(children)):
        stored = kept.get(i)
        rows.append(
            LiteRow(
                id=stored[0] if stored else new_id_of[i],
                parent_feature_id=parents[i],
                child_feature_id=children[i],
                relationship_kind=kind,
                derived_from_ingestion_run_id=(
                    stored[1] if stored else str(r.derived_from_ingestion_run_id)
                ),
                valid_from=stored[2] if stored else r.valid_from,
                created_at=stored[3] if stored else now,
            )
        )
    return rows


def _current_identical_edges(
    con: Any, kind: str, parents: list[str], children: list[str]
) -> dict[int, tuple[str, Any, Any, Any]]:
    """Batch index -> (id, derived_from_ingestion_run_id, valid_from,
    created_at) of every proposed edge that is already current, exactly as the
    columnar path would write it."""
    import pyarrow as pa

    con.register(
        "_col_rel_cmp",
        pa.table(
            {"idx": list(range(len(children))), "parent": parents, "child": children}
        ),
    )
    try:
        rows = con.execute(
            "SELECT c.idx, CAST(rel.id AS VARCHAR), "
            "CAST(rel.derived_from_ingestion_run_id AS VARCHAR), "
            "rel.valid_from, rel.created_at "
            "FROM _col_rel_cmp c JOIN curated.feature_relationship rel "
            "ON rel.is_current = TRUE AND rel.scenario_id IS NULL "
            "AND rel.relationship_kind = ? "
            "AND rel.child_feature_id = CAST(c.child AS UUID) "
            "AND rel.parent_feature_id = CAST(c.parent AS UUID) "
            "WHERE rel.relationship_metric IS NULL AND rel.distance_m IS NULL "
            "AND NOT rel.is_removal "
            "AND CAST(rel.metadata_json AS VARCHAR) = '{}'",
            [kind],
        ).fetchall()
    finally:
        con.unregister("_col_rel_cmp")
    return {int(idx): (rid, run_id, vf, ca) for idx, rid, run_id, vf, ca in rows}


__all__ = ["LiteRow", "apply_columnar_batch"]
