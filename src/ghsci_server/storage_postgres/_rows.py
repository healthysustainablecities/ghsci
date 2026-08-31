"""Row helpers shared by the Postgres repositories.

Small on purpose. The DuckDB adapter needs `coerce_json` because DuckDB hands
back a JSON column as a string; psycopg decodes JSONB to a Python object already,
so the equivalent here only has to cope with a column being NULL.
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row


def dict_cursor(conn: psycopg.Connection[Any]) -> psycopg.Cursor[dict[str, Any]]:
    return conn.cursor(row_factory=dict_row)


def json_or(value: Any, default: Any) -> Any:
    """JSONB comes back decoded; a NULL column comes back as None."""
    return default if value is None else value


def aware_identity(value: Any) -> Any:
    """``row_mapping.Aware`` hook: psycopg's TIMESTAMPTZ is already aware."""
    return value
