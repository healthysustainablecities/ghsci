"""The scratch DuckDB connection is one per process, not one per reader.

`open_project_backend` builds a fresh project handle (and so a fresh tile
reader) per call, and the close() chain is a documented no-op — so a
per-reader scratch connection leaked one in-memory DuckDB per network-tile
request. The reader now shares a module-level singleton.
"""

from __future__ import annotations

import os
from typing import Any

import pytest

pytest.importorskip("psycopg", reason="the server extra is not installed")

from tests._support.backends import POSTGRES_DSN_ENV  # noqa: E402


def test_two_readers_share_one_scratch_connection(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    dsn = os.environ.get(POSTGRES_DSN_ENV)
    if not dsn:
        pytest.skip(f"{POSTGRES_DSN_ENV} is not set")
    from ghsci.storage.duckdb import tile as duck_tile
    from ghsci_server.storage_postgres import PostgresBackend
    from ghsci_server.storage_postgres import tile as pg_tile

    calls = {"n": 0}
    real = duck_tile.scratch_spatial_connection

    def counting() -> Any:
        calls["n"] += 1
        return real()

    monkeypatch.setattr(duck_tile, "scratch_spatial_connection", counting)
    monkeypatch.setattr(pg_tile, "_SCRATCH_DUCK", None)

    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    schema = f"ghsci_duck1_{worker}_{abs(hash(str(tmp_path))) % 10**8}"
    backend = PostgresBackend(dsn=dsn, schema=schema)
    try:
        from ghsci.storage.ids import ProjectId, new_row_id

        pid = ProjectId(new_row_id())
        first = backend.open_project_backend(pid)
        second = backend.open_project_backend(pid)
        assert first is not second, "handles are deliberately uncached"
        # Reach the lazy connection the way the readers do: under the lock.
        with pg_tile._SCRATCH_DUCK_LOCK:
            assert pg_tile._scratch_duckdb() is pg_tile._scratch_duckdb()
        assert calls["n"] == 1, "one process-wide connection, however many readers"
    finally:
        monkeypatch.setattr(pg_tile, "_SCRATCH_DUCK", None)
        backend.drop_schemas()
        backend.close()
