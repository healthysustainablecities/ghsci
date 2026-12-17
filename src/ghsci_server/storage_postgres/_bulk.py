"""Bulk writes that stay inside PostgreSQL's limits whatever the batch size.

One statement binding a whole batch as arrays fails once the batch is large:
PostgreSQL refuses any single protocol message over 1 GB ("Cannot enlarge string
buffer containing 1073741808 bytes by 32 more bytes"), which Rome's heat step hit
with 2.75 M observations. ``insert_rows`` streams the batch instead:

* ``COPY ... FROM STDIN`` where the session may use it. COPY travels as small
  CopyData messages, so no message limit applies, and it is the fastest load path
  (measured here at 24.7 % over the unnest insert on 1.6 M London sample points;
  see ``columnar_apply``). Text format: binary needs a dumper per Python type and
  applies no casts, and measured slower on this project's rows.
* ``INSERT ... SELECT FROM unnest(...)`` where row-level security is active for
  the session, because PostgreSQL refuses COPY FROM there ("COPY FROM not
  supported with row-level security"). The deployed application runs as the
  table owner and RLS is ENABLEd, not FORCEd, so only the restricted runtime role
  takes this path.

Both run in ``WRITE_WINDOW``-row windows so the client never holds more than one
window's encoded rows, and the reads around a write window with the same constant.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from itertools import batched
from typing import Any

from psycopg import sql

#: Rows per statement or COPY stream. Big enough that per-statement cost is noise,
#: small enough that one window's bound arrays sit far below the 1 GB message
#: limit (a wide observation row encodes to ~400 bytes: ~40 MB per window).
WRITE_WINDOW = 100_000


def windows[T](items: Sequence[T]) -> Iterator[tuple[int, Sequence[T]]]:
    """``items`` as ``(offset, slice)`` pairs of at most ``WRITE_WINDOW`` rows."""
    for start in range(0, len(items), WRITE_WINDOW):
        yield start, items[start : start + WRITE_WINDOW]


def copy_allowed(conn: Any, table: str) -> bool:
    """Whether COPY FROM may write ``table`` in this session (row security off)."""
    return not conn.execute(
        "SELECT row_security_active(%s::regclass)", (table,)
    ).fetchone()[0]


def insert_rows(
    conn: Any,
    table: str,
    columns: Sequence[tuple[str, str]],
    rows: Iterable[Sequence[Any]],
) -> None:
    """Append ``rows`` (one value per ``columns`` entry, as ``(name, sql type)``)
    to ``table`` on the caller's connection and transaction."""
    names = sql.SQL(", ").join(sql.Identifier(name) for name, _ in columns)
    target = sql.Identifier(table)
    if copy_allowed(conn, table):
        statement = sql.SQL("COPY {} ({}) FROM STDIN").format(target, names)
        for window in batched(rows, WRITE_WINDOW):
            with conn.cursor() as cur, cur.copy(statement) as copy:
                for row in window:
                    copy.write_row(row)
        return
    statement = sql.SQL("INSERT INTO {} ({}) SELECT * FROM unnest({})").format(
        target,
        names,
        sql.SQL(", ").join(_array_param(kind) for _, kind in columns),
    )
    for window in batched(rows, WRITE_WINDOW):
        conn.execute(statement, [list(column) for column in zip(*window, strict=True)])


def _array_param(kind: str) -> sql.Composable:
    """One column's array parameter. Geometry is bound as ``text[]`` and cast:
    PostGIS's array delimiter is ``:``, so an untyped array literal of EWKB text
    would parse as one element."""
    if kind == "geometry":
        return sql.SQL("%s::text[]::geometry[]")
    return sql.SQL("%s::{}[]").format(sql.SQL(kind))
