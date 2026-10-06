"""Postgres migration ``0017``: drafts that never chose a grid keep the fishnet.

The Postgres expression of ``global/0002``, pinned on the same cases as
``tests/contract/duckdb/test_draft_aggregation_pin.py``. The upgrade path: a
deployment that has not applied ``0017`` holds the drafts, and booting the
adapter applies it to them.
"""

from __future__ import annotations

import json
import os
from typing import Any
from uuid import uuid4

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

import psycopg  # noqa: E402

from ghsci.settings.draft import normalize_draft  # noqa: E402
from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402
from tests.contract.duckdb.test_draft_aggregation_pin import CASES  # noqa: E402

_PIN = "0017_pin_implicit_draft_aggregation.sql"
_FISHNET = {"method": "metric_regular"}


def test_booting_applies_0017_to_drafts_that_never_chose_a_grid(tmp_path: Any) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci_server.storage_postgres import PostgresBackend

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_pin_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    handle = PostgresBackend(dsn=dsn, schema=schema)
    try:
        ids = {label: str(uuid4()) for label, *_ in CASES}
        with psycopg.connect(dsn) as conn:
            for i, (label, draft, _pinned, _grid) in enumerate(CASES):
                conn.execute(
                    f'INSERT INTO "{schema}".projects '
                    "(id, codename, name, draft_config_json) VALUES (%s, %s, %s, %s)",
                    (
                        ids[label],
                        f"p{i}",
                        label,
                        None if draft is None else json.dumps(draft),
                    ),
                )
            # As if this deployment were one release behind.
            conn.execute(f'DELETE FROM "{schema}"._migration WHERE name = %s', (_PIN,))
        handle.close()
        handle = PostgresBackend(dsn=dsn, schema=schema)

        with psycopg.connect(dsn) as conn:
            applied = conn.execute(
                f'SELECT count(*) FROM "{schema}"._migration WHERE name = %s', (_PIN,)
            ).fetchone()
            assert applied == (1,)
            for label, draft, pinned, grid in CASES:
                row = conn.execute(
                    f'SELECT draft_config_json FROM "{schema}".projects WHERE id = %s',
                    (ids[label],),
                ).fetchone()
                assert row is not None
                stored = row[0]
                expected = {**draft, "aggregation": _FISHNET} if pinned else draft  # type: ignore[dict-item]
                assert stored == expected, label
                if grid is not None:
                    assert normalize_draft(stored)["aggregation"]["method"] == grid, (
                        label
                    )
    finally:
        handle.drop_schemas()
        handle.close()
