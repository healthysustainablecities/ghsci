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

from datetime import UTC
from typing import Any

import duckdb

from ghsci.storage._fk import inactive_feature_ids_error, unknown_feature_ids_error


def aware(dt: Any) -> Any:
    """Attach UTC tz to a DuckDB-returned naive datetime."""
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=UTC)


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
    placeholders = ",".join(["?"] * len(ids))
    found_rows = con.execute(
        f"SELECT id FROM curated.feature WHERE id IN ({placeholders})",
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
    placeholders = ",".join(["?"] * len(ids))
    rows = con.execute(
        f"SELECT id, is_current FROM curated.feature WHERE id IN ({placeholders})",
        list(ids),
    ).fetchall()
    found = {str(r[0]) for r in rows}
    missing = ids - found
    if missing:
        raise unknown_feature_ids_error(entity, missing)
    inactive = {str(fid) for fid, is_current in rows if not is_current}
    if inactive:
        raise inactive_feature_ids_error(entity, inactive)
