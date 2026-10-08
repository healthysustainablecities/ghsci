"""Apply one draft-pinning migration to stored Postgres drafts, as booting does.

The Postgres half of ``tests/contract/duckdb/_draft_pins.py``: the drafts are
stored one release behind (``pin`` not yet applied), the adapter boots and applies
it, and the drafts come back as stored afterwards, in order.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4


def postgres_pinned(dsn: str, tmp_path: Path, pin: str, drafts: list[Any]) -> list[Any]:
    import psycopg

    from ghsci_server.storage_postgres import PostgresBackend
    from tests._support.backends import _unique_schema

    schema = _unique_schema(tmp_path)
    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        ids = [str(uuid4()) for _ in drafts]
        with psycopg.connect(dsn) as conn:
            for i, (pid, draft) in enumerate(zip(ids, drafts, strict=True)):
                conn.execute(
                    f'INSERT INTO "{schema}".projects '
                    "(id, codename, name, draft_config_json) VALUES (%s, %s, %s, %s)",
                    (
                        pid,
                        f"p{i}",
                        f"p{i}",
                        None if draft is None else json.dumps(draft),
                    ),
                )
            # As if this deployment were one release behind.
            conn.execute(f'DELETE FROM "{schema}"._migration WHERE name = %s', (pin,))
        handle.close()
        handle = PostgresBackend(dsn=dsn, schema=schema)

        with psycopg.connect(dsn) as conn:
            applied = conn.execute(
                f'SELECT count(*) FROM "{schema}"._migration WHERE name = %s', (pin,)
            ).fetchone()
            assert applied == (1,)
            stored = []
            for pid in ids:
                row = conn.execute(
                    f'SELECT draft_config_json FROM "{schema}".projects WHERE id = %s',
                    (pid,),
                ).fetchone()
                assert row is not None
                stored.append(row[0])
            return stored
    finally:
        handle.drop_schemas()
        handle.close()
