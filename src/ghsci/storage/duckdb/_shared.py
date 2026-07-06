"""Small helpers shared across the DuckDB repository adapters.

Consolidates two things every adapter previously hand-copied:

* ``aware`` — re-attach UTC to a naive ``datetime`` returned by DuckDB
  (was an identical ``_aware`` in 8 adapter modules).
* ``validate_feature_ids_exist`` — the in-transaction application-layer FK
  check against ``curated.feature`` (was duplicated in the observation,
  indicator_result and feature_relationship adapters). The shared error
  message lives in :mod:`ghsci.storage._fk` as the single source of truth.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import duckdb

from ghsci.storage._fk import inactive_feature_ids_error, unknown_feature_ids_error


def aware(dt: Any) -> Any:
    """Attach UTC tz to a DuckDB-returned naive datetime."""
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


def coerce_json(value: Any) -> Any:
    """Normalize a DuckDB JSON column to its Python value.

    DuckDB returns a JSON/TEXT column either as a raw ``str`` or, depending on
    the column type, already-parsed. This mirrors the per-field
    ``json.loads(v) if isinstance(v, str) else v`` the adapters hand-rolled at
    every JSON column — the single source so the coercion can't drift."""
    return json.loads(value) if isinstance(value, str) else value


def fetch_all_dicts(result: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Map every row of an executed DuckDB ``result`` to a column-name dict.

    Pass the value returned by ``con.execute(sql, params)``; the column names
    come from ``result.description`` so the row→model mapping is **by name**,
    not by positional ``row[N]`` index (which silently shifts every field when a
    column is inserted mid-``SELECT`` and the type checker can't catch it)."""
    columns = [c[0] for c in result.description]
    return [dict(zip(columns, row, strict=True)) for row in result.fetchall()]


def fetch_one_dict(result: duckdb.DuckDBPyConnection) -> dict[str, Any] | None:
    """Like :func:`fetch_all_dicts` for a single row; ``None`` when no row."""
    columns = [c[0] for c in result.description]
    row = result.fetchone()
    return dict(zip(columns, row, strict=True)) if row is not None else None


def placeholders(n: int) -> str:
    """``?`` placeholders for an ``IN (...)`` clause: ``placeholders(3) == "?,?,?"``.

    The bind-parameter form is what keeps these queries injection-safe (the ids
    are never string-interpolated into the SQL). Centralised here because the
    same one-liner was copied across ~10 adapter call sites."""
    return ",".join(["?"] * n)


def retire_current_by_ids(
    con: duckdb.DuckDBPyConnection,
    *,
    table: str,
    id_column: str,
    ids: Sequence[str],
    now: datetime,
    extra_predicate: str = "",
    extra_params: Sequence[Any] = (),
    chunk_size: int = 5000,
) -> None:
    """SCD-2 *retire*: close the current rows of ``table`` whose ``id_column`` is in
    ``ids`` (``valid_to = now``, ``is_current = FALSE``), chunking the ``IN`` list to
    dodge DuckDB's row-value-``IN`` binder blow-up on large batches.

    ``extra_predicate`` adds caller-owned ``AND`` conditions (e.g.
    ``"AND scenario_id IS NULL AND relationship_kind = ?"``); its bind params go in
    ``extra_params``, bound before each id chunk. ``table`` / ``id_column`` /
    ``extra_predicate`` are trusted adapter literals (never user input), so the
    f-string interpolation is injection-safe — the ids themselves are always bound.

    Centralised because the ``UPDATE … SET valid_to=?, is_current=FALSE WHERE
    is_current=TRUE …`` retire — the current-row-cardinality invariant of the SCD-2
    temporal model — was copy-pasted across the feature / observation / relationship
    adapters."""
    id_list = list(ids)
    for start in range(0, len(id_list), chunk_size):
        chunk = id_list[start : start + chunk_size]
        ph = placeholders(len(chunk))
        con.execute(
            f"UPDATE {table} SET valid_to = ?, is_current = FALSE "
            f"WHERE is_current = TRUE {extra_predicate} "
            f"AND {id_column} IN ({ph})",
            [now, *extra_params, *chunk],
        )


def bulk_insert_arrow(
    con: duckdb.DuckDBPyConnection,
    *,
    relation: str,
    columns: dict[str, Any],
    insert_sql: str,
) -> None:
    """Bulk-INSERT an Arrow table via a temp registered relation.

    Registers ``columns`` (a pyarrow column→values dict) under the temp name
    ``relation``, runs ``insert_sql`` (which must read ``FROM {relation}``), and
    **always** unregisters it. The single home for the
    register→INSERT→unregister scaffolding every bulk-write path used to copy —
    and the one place the ``unregister`` can't be forgotten (a leaked relation
    collides with the next same-named register). DuckDB-Arrow zero-copy binds one
    value-vector per column, not one per row — 5-10x faster than per-row VALUES
    at scale.
    """
    import pyarrow as pa

    con.register(relation, pa.table(columns))
    try:
        con.execute(insert_sql)
    finally:
        con.unregister(relation)


def validate_feature_ids_exist(
    con: duckdb.DuckDBPyConnection,
    ids: set[str],
    *,
    entity: str,
) -> None:
    """Raise ``NotFoundError`` if any id in ``ids`` is absent from
    ``curated.feature``.

    ``ids`` is the set of distinct feature_id strings to check; an empty set
    is a no-op. Runs a single ``SELECT ... WHERE id IN (...)`` so the cost is
    O(unique features) regardless of batch size. Call inside the same
    ``atomic()`` block as the write it guards.
    """
    if not ids:
        return
    ph = placeholders(len(ids))
    found_rows = con.execute(
        f"SELECT id FROM curated.feature WHERE id IN ({ph})",
        list(ids),
    ).fetchall()
    found = {str(r[0]) for r in found_rows}
    missing = ids - found
    if missing:
        raise unknown_feature_ids_error(entity, missing)


def validate_feature_ids_current(
    con: duckdb.DuckDBPyConnection,
    ids: set[str],
    *,
    entity: str,
) -> None:
    """Raise when any referenced feature is absent or not current."""
    if not ids:
        return
    ph = placeholders(len(ids))
    rows = con.execute(
        f"SELECT id, is_current FROM curated.feature WHERE id IN ({ph})",
        list(ids),
    ).fetchall()
    found = {str(r[0]) for r in rows}
    missing = ids - found
    if missing:
        raise unknown_feature_ids_error(entity, missing)
    inactive = {str(fid) for fid, is_current in rows if not is_current}
    if inactive:
        raise inactive_feature_ids_error(entity, inactive)
