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
- ``applied`` rows are built from the write-side columns (plus the no-op
  branch's existing rows) as lightweight slotted objects — no re-SELECT of
  every inserted row, no per-row pydantic. Consumers duck-read attributes
  (``_upstreams``/downstream loaders), so the lighter type is contract-safe.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from ghsci.loaders.columnar import ColumnarCuratedBatch
from ghsci.storage.duckdb._shared import bulk_insert_arrow, retire_current_by_ids
from ghsci.storage.duckdb.transactions import atomic

_LOOKUP_CHUNK = 5000


@dataclass(slots=True)
class LiteRow:
    """Duck-typed applied row (feature/observation/relationship shapes share
    it; unused fields stay ``None``)."""

    id: Any
    feature_type_id: Any = None
    type_slug: str | None = None
    source_id: Any = None
    ingestion_run_id: Any = None
    geometry_wkb_hex: str | None = None
    name: str | None = None
    source_record_ref: str | None = None
    attributes_json: dict[str, Any] | None = None
    valid_from: Any = None
    valid_to: Any = None
    is_current: bool = True
    created_at: Any = None
    # observation extras
    feature_id: Any = None
    attribute_key: str | None = None
    value_numeric: float | None = None
    quality_flag: str | None = None
    unit: str | None = None
    # relationship extras
    parent_feature_id: Any = None
    child_feature_id: Any = None
    relationship_kind: str | None = None
    derived_from_ingestion_run_id: Any = None


def _register_ids(con: Any, name: str, ids: list[str]) -> None:
    import pyarrow as pa

    con.register(name, pa.table({"id": ids}))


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


def apply_columnar_batch(con: Any, batch: ColumnarCuratedBatch) -> dict[str, list[Any]]:
    """Apply the columnar batch atomically; return applied lite rows."""
    now = datetime.now(UTC)
    with atomic(con):
        applied_ids, applied_features = _apply_features(con, batch, now)
        # Same inter-repo hygiene ordering as the row path.
        con.execute(
            "UPDATE curated.observation SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND feature_id NOT IN "
            "(SELECT id FROM curated.feature WHERE is_current = TRUE)",
            [now],
        )
        from ghsci.storage.duckdb.feature_relationship import (
            _retire_relationships_with_retired_endpoints,
        )

        _retire_relationships_with_retired_endpoints(con, now=now)
        applied_obs = _apply_observations(con, batch, applied_ids, now)
        applied_rels = _apply_relationships(con, batch, applied_ids, now)
    return {
        "features": applied_features,
        "observations": applied_obs,
        "relationships": applied_rels,
    }


def _apply_features(
    con: Any, batch: ColumnarCuratedBatch, now: datetime
) -> tuple[list[str], list[LiteRow]]:
    f = batch.features
    n = len(f)
    ftype = str(f.feature_type_id)
    src = str(f.source_id)
    run_id = str(f.ingestion_run_id)

    # Duplicate-identity rejection (scalar type/source → refs alone decide).
    seen: dict[str, int] = {}
    for idx, ref in enumerate(f.source_record_ref):
        if ref in seen:
            from ghsci.storage.errors import PreconditionFailedError

            raise PreconditionFailedError(
                f"FeatureWrite batch has duplicate identity tuples: "
                f"writes #{seen[ref]} and #{idx} share "
                f"(feature_type_id={ftype!r}, source_id={src!r}, "
                f"source_record_ref={ref!r})",
            )
        seen[ref] = idx

    # Existing-current lookup, chunked exactly like the row path.
    existing: dict[str, tuple[Any, ...]] = {}
    from ghsci.storage.duckdb._shared import placeholders

    refs = f.source_record_ref
    for start in range(0, n, _LOOKUP_CHUNK):
        chunk = refs[start : start + _LOOKUP_CHUNK]
        ph = placeholders(len(chunk))
        rows = con.execute(
            "SELECT source_record_ref, id, type_slug, name, attributes_json, "
            "ST_AsHEXWKB(geometry) "
            "FROM curated.feature "
            "WHERE is_current = TRUE AND feature_type_id = ? AND source_id = ? "
            f"AND source_record_ref IN ({ph})",
            [ftype, src, *chunk],
        ).fetchall()
        for row in rows:
            existing[row[0]] = row

    applied_ids: list[str] = []
    applied_rows: list[LiteRow] = []
    insert_pos: list[int] = []
    insert_ids: list[str] = []
    retire_refs: list[str] = []

    if not existing:
        # First-apply fast path: every row inserts under its provisional id.
        insert_pos = list(range(n))
        insert_ids = [str(i) for i in f.ids]
        applied_ids = insert_ids
    else:
        for i in range(n):
            ref = refs[i]
            row = existing.get(ref)
            if row is not None:
                attrs = f.attributes_json[i] or {}
                if (
                    row[2] == f.type_slug
                    and row[3] == f.name
                    and json.loads(row[4] or "{}") == attrs
                    and (row[5] or "").upper() == f.geometry_wkb_hex[i].upper()
                ):
                    applied_ids.append(str(row[1]))  # branch 1: no-op
                    continue
                retire_refs.append(ref)  # branch 3: retire + fresh id
                new_id = str(uuid4())
            else:
                new_id = str(f.ids[i])  # branch 2: first insert
            applied_ids.append(new_id)
            insert_pos.append(i)
            insert_ids.append(new_id)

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

    # Run-scoped orphan retirement — identical statement to the row path.
    import pyarrow as pa

    con.register("_feat_keep_refs", pa.table({"ref": list(set(refs))}))
    con.register("_feat_keep_runs", pa.table({"run": [run_id]}))
    try:
        con.execute(
            "UPDATE curated.feature SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND feature_type_id = ? AND source_id = ? "
            "AND source_record_ref NOT IN (SELECT ref FROM _feat_keep_refs) "
            "AND ingestion_run_id::VARCHAR NOT IN "
            "(SELECT run FROM _feat_keep_runs)",
            [now, ftype, src],
        )
    finally:
        con.unregister("_feat_keep_refs")
        con.unregister("_feat_keep_runs")

    if insert_pos:
        m = len(insert_pos)
        bulk_insert_arrow(
            con,
            relation="_feat_bulk_insert",
            columns={
                "id": insert_ids,
                "feature_type_id": [ftype] * m,
                "type_slug": [f.type_slug] * m,
                "source_id": [src] * m,
                "ingestion_run_id": [run_id] * m,
                "geometry_wkb_hex": [f.geometry_wkb_hex[i] for i in insert_pos],
                "name": [f.name] * m,
                "source_record_ref": [refs[i] for i in insert_pos],
                "attributes_json": [
                    json.dumps(f.attributes_json[i] or {}) for i in insert_pos
                ],
                "valid_from": [f.valid_from] * m,
                "valid_to": [None] * m,
                "is_current": [True] * m,
                "created_at": [now] * m,
            },
            insert_sql=(
                "INSERT INTO curated.feature ("
                " id, feature_type_id, type_slug, source_id, ingestion_run_id, "
                " geometry, name, source_record_ref, attributes_json, "
                " valid_from, valid_to, is_current, created_at) "
                "SELECT id, feature_type_id, type_slug, source_id, "
                " ingestion_run_id, ST_GeomFromHEXWKB(geometry_wkb_hex), "
                " name, source_record_ref, attributes_json, "
                " valid_from, valid_to, is_current, created_at "
                "FROM _feat_bulk_insert"
            ),
        )

    for i in range(n):
        row = existing.get(refs[i]) if existing else None
        if row is not None and applied_ids[i] == str(row[1]):
            applied_rows.append(
                LiteRow(
                    id=row[1],
                    feature_type_id=f.feature_type_id,
                    type_slug=row[2],
                    source_id=f.source_id,
                    ingestion_run_id=f.ingestion_run_id,
                    geometry_wkb_hex=row[5],
                    name=row[3],
                    source_record_ref=refs[i],
                    attributes_json=json.loads(row[4] or "{}"),
                    valid_from=f.valid_from,
                    created_at=now,
                )
            )
        else:
            applied_rows.append(
                LiteRow(
                    id=applied_ids[i],
                    feature_type_id=f.feature_type_id,
                    type_slug=f.type_slug,
                    source_id=f.source_id,
                    ingestion_run_id=f.ingestion_run_id,
                    geometry_wkb_hex=f.geometry_wkb_hex[i],
                    name=f.name,
                    source_record_ref=refs[i],
                    attributes_json=f.attributes_json[i],
                    valid_from=f.valid_from,
                    created_at=now,
                )
            )
    return applied_ids, applied_rows


def _apply_observations(
    con: Any, batch: ColumnarCuratedBatch, applied_ids: list[str], now: datetime
) -> list[LiteRow]:
    o = batch.observations
    if o is None or len(o) == 0:
        return []
    feature_ids = [applied_ids[int(i)] for i in o.feature_idx]
    _validate_feature_ids_current_bulk(con, feature_ids, entity="observation")

    # Retire current same-key observations for these features in ONE
    # registered anti-join UPDATE (the row path chunks 1000-id IN lists).
    _register_ids(con, "_col_obs_feat", list(set(feature_ids)))
    try:
        con.execute(
            "UPDATE curated.observation SET valid_to = ?, is_current = FALSE "
            "WHERE is_current = TRUE AND attribute_key = ? "
            "AND feature_id::VARCHAR IN (SELECT id FROM _col_obs_feat)",
            [now, o.attribute_key],
        )
    finally:
        con.unregister("_col_obs_feat")

    m = len(o)
    new_ids = [str(uuid4()) for _ in range(m)]
    src = str(o.source_id)
    run_id = str(o.ingestion_run_id)
    bulk_insert_arrow(
        con,
        relation="_obs_bulk_insert",
        columns={
            "id": new_ids,
            "feature_id": feature_ids,
            "source_id": [src] * m,
            "ingestion_run_id": [run_id] * m,
            "attribute_key": [o.attribute_key] * m,
            "value_type": [o.value_type] * m,
            "value_numeric": o.value_numeric,
            "value_text": [None] * m,
            "value_json": [None] * m,
            "unit": [o.unit] * m,
            "quality_flag": o.quality_flag,
            "confidence": [None] * m,
            "lineage_json": [json.dumps(d or {}) for d in o.lineage_json],
            "valid_from": [o.valid_from] * m,
            "valid_to": [None] * m,
            "is_current": [True] * m,
            "created_at": [now] * m,
        },
        insert_sql=(
            "INSERT INTO curated.observation ("
            " id, feature_id, source_id, ingestion_run_id, attribute_key, "
            " value_type, value_numeric, value_text, value_json, unit, "
            " quality_flag, confidence, lineage_json, valid_from, valid_to, "
            " is_current, created_at) "
            "SELECT id, feature_id, source_id, ingestion_run_id, attribute_key, "
            " value_type, value_numeric, value_text, value_json, unit, "
            " quality_flag, confidence, lineage_json, valid_from, valid_to, "
            " is_current, created_at "
            "FROM _obs_bulk_insert"
        ),
    )
    return [
        LiteRow(
            id=new_ids[i],
            feature_id=feature_ids[i],
            source_id=o.source_id,
            ingestion_run_id=o.ingestion_run_id,
            attribute_key=o.attribute_key,
            value_numeric=o.value_numeric[i],
            quality_flag=o.quality_flag[i],
            unit=o.unit,
            valid_from=o.valid_from,
            created_at=now,
        )
        for i in range(m)
    ]


def _apply_relationships(
    con: Any, batch: ColumnarCuratedBatch, applied_ids: list[str], now: datetime
) -> list[LiteRow]:
    r = batch.relationships
    if r is None or len(r) == 0:
        return []
    from ghsci.storage._closure_read import assert_acyclic_containment
    from ghsci.storage.duckdb.feature_relationship import (
        _retire_relationships_with_retired_endpoints,
    )

    kind = r.relationship_kind
    parents = [str(p) for p in r.parent_ids]
    children = [applied_ids[int(i)] for i in r.child_idx]

    _validate_feature_ids_current_bulk(
        con, parents + children, entity="feature_relationship"
    )

    # The columnar loaders emit the containment fast case: children are this
    # batch's fresh features and never parents. Guard the assumption rather
    # than silently mis-handling an intra-batch chain.
    if set(children) & set(parents):
        raise ValueError(
            "columnar relationship apply supports the containment fast case "
            "only (no intra-batch parent/child chains); use the row path."
        )

    parent_of = {
        str(c): str(p)
        for c, p in con.execute(
            "SELECT child_feature_id, parent_feature_id "
            "FROM curated.feature_relationship "
            "WHERE is_current = TRUE AND scenario_id IS NULL "
            "AND relationship_kind = ?",
            [kind],
        ).fetchall()
    }
    for p, c in zip(parents, children, strict=True):
        assert_acyclic_containment(parent_of, p, c, context={"parent": p, "child": c})

    # One-parent-per-child retire, registered anti-join form.
    _register_ids(con, "_col_rel_children", list(set(children)))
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
    new_ids = [str(uuid4()) for _ in range(m)]
    run_id = str(r.derived_from_ingestion_run_id)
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
    _retire_relationships_with_retired_endpoints(con, now=now, kind=kind)
    return [
        LiteRow(
            id=new_ids[i],
            parent_feature_id=parents[i],
            child_feature_id=children[i],
            relationship_kind=kind,
            derived_from_ingestion_run_id=run_id,
            valid_from=r.valid_from,
            created_at=now,
        )
        for i in range(m)
    ]


__all__ = ["LiteRow", "apply_columnar_batch"]
