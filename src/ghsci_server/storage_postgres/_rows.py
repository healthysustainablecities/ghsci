"""Row helpers shared by the Postgres repositories.

Small on purpose. The DuckDB adapter needs `coerce_json` because DuckDB hands
back a JSON column as a string; psycopg decodes JSONB to a Python object already,
so the equivalent here only has to cope with a column being NULL.
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row

from ghsci.storage._fk import inactive_feature_ids_error, unknown_feature_ids_error
from ghsci.storage.ids import ProjectId


def dict_cursor(conn: psycopg.Connection[Any]) -> psycopg.Cursor[dict[str, Any]]:
    return conn.cursor(row_factory=dict_row)


def json_or(value: Any, default: Any) -> Any:
    """JSONB comes back decoded; a NULL column comes back as None."""
    return default if value is None else value


def aware_identity(value: Any) -> Any:
    """``row_mapping.Aware`` hook: psycopg's TIMESTAMPTZ is already aware."""
    return value


def validate_feature_ids_current(
    conn: Any, project_id: ProjectId, ids: set[str], *, entity: str
) -> None:
    """Every referenced feature must exist AND be current.

    A foreign key could cover existence but says nothing about currency, and
    currency is the half that matters — a row written against a feature an
    orphaning re-apply just retired would be invisible to every read. Same two
    typed errors as the DuckDB adapter.
    """
    if not ids:
        return
    rows = conn.execute(
        "SELECT id, is_current FROM feature WHERE project_id = %s AND id = ANY(%s)",
        (project_id, sorted(ids)),
    ).fetchall()
    found = {str(r[0]) for r in rows}
    missing = ids - found
    if missing:
        raise unknown_feature_ids_error(entity, missing)
    inactive = {str(fid) for fid, is_current in rows if not is_current}
    if inactive:
        raise inactive_feature_ids_error(entity, inactive)


def feature_types_for_ids(
    conn: Any, project_id: ProjectId, ids: set[str]
) -> dict[str, str]:
    """``{feature_id: type_slug}`` for the project's features in ``ids``."""
    rows = conn.execute(
        "SELECT id, type_slug FROM feature WHERE project_id = %s AND id = ANY(%s)",
        (project_id, sorted(ids)),
    ).fetchall()
    return {str(r[0]): r[1] for r in rows}
