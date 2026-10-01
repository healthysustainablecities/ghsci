"""Experiment: COPY stages for inserts; reuse a reference stage for identity work."""

import re
from contextlib import contextmanager
from unittest.mock import patch

from ghsci_server.storage_postgres._connection import PostgresConnections


@contextmanager
def candidate():
    original = PostgresConnections.connection
    counts = {"copy_calls": 0, "reference_reuses": 0}

    class Proxy:
        def __init__(self, conn):
            self.conn = conn
            self.refs = None

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def stage(self, definition, rows):
            table = f"copy_probe_{counts['copy_calls']}"
            self.conn.execute(
                f"CREATE TEMP TABLE {table} ({definition}) ON COMMIT DROP"
            )
            with self.conn.cursor().copy(f"COPY {table} FROM STDIN") as copy:
                for row in rows:
                    copy.write_row(row)
            counts["copy_calls"] += 1
            return table

        def execute(self, query, params=None, **kwargs):
            if not isinstance(query, str):
                return self.conn.execute(query, params, **kwargs)
            if query.startswith("SELECT ref, min(idx), max(idx) FROM unnest"):
                self.refs = self.stage(
                    "ref text, idx bigint",
                    ((ref, i + 1) for i, ref in enumerate(params[0])),
                )
                self.conn.execute(f"ANALYZE {self.refs}")
                return self.conn.execute(
                    f"SELECT ref, min(idx), max(idx) FROM {self.refs} GROUP BY ref HAVING count(*) > 1 ORDER BY min(idx) LIMIT 1"
                )
            if (
                self.refs
                and "JOIN unnest(%s::text[]) WITH ORDINALITY AS t(ref, idx)" in query
            ):
                counts["reference_reuses"] += 1
                return self.conn.execute(
                    query.replace(
                        "JOIN unnest(%s::text[]) WITH ORDINALITY AS t(ref, idx)",
                        f"JOIN {self.refs} t",
                    ),
                    params[1:],
                )
            if self.refs and "source_record_ref <> ALL(%s)" in query:
                counts["reference_reuses"] += 1
                return self.conn.execute(
                    query.replace(
                        "source_record_ref <> ALL(%s)",
                        f"source_record_ref NOT IN (SELECT ref FROM {self.refs})",
                    ),
                    params[:4] + params[5:],
                )
            if query.startswith("INSERT INTO ") and "FROM unnest(" in query:
                match = re.search(r"FROM unnest\((.*?)\) AS u\((.*?)\)$", query)
                if match:
                    types = re.findall(r"%s::([^,]+)\[\]", match[1])
                    columns = match[2].split(", ")
                    assert len(types) == len(columns)
                    n = len(types)
                    table = self.stage(
                        ", ".join(
                            f"{col} {typ}"
                            for col, typ in zip(columns, types, strict=True)
                        ),
                        zip(*params[-n:], strict=True),
                    )
                    return self.conn.execute(
                        query[: match.start()] + f"FROM {table} u", params[:-n]
                    )
            return self.conn.execute(query, params, **kwargs)

    @contextmanager
    def connection(self):
        with original(self) as conn:
            yield Proxy(conn)

    with patch.object(PostgresConnections, "connection", connection):
        yield counts
